# SPDX-License-Identifier: GPL-3.0-or-later
"""Native two-family shared GPU acceptance. Never run without the explicit GPU gate.

Prepare/selfcheck are CPU-only. Native: --allow-native-gpu-window with --zip OR
--addon-root (the flat blender_ai_bridge package, not its parent). All Blender
profiles/work are disposable F:/Temp children; reports remain in .studio-cache.
"""
from __future__ import annotations
import argparse
import hashlib
import http.server
import importlib
import json
import os
from pathlib import Path
import queue
import shutil
import struct
import subprocess
import sys
import threading
import tempfile
import time
import tomllib
import types
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / ".studio-cache" / "shared-gpu-native-20261104"
FLAGS = ["--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1"]


def native_parent_identity(parent):
    """Explicit native TEST path anchor; unrelated to immutable runtime lifetime locks."""
    parent=Path(parent)
    assert parent.is_absolute() and parent==parent.resolve(strict=True)
    assert not parent.is_symlink() and not getattr(parent,'is_junction',lambda:False)()
    stat=parent.stat();assert parent.is_dir() and stat.st_ino
    return [stat.st_dev,stat.st_ino]


def validate_native_run(run,parent,prefix,expected_parent=None):
    parent=Path(parent);run=Path(run)
    identity=native_parent_identity(parent)
    if expected_parent is not None:assert identity==list(expected_parent),'Native TEST parent identity changed'
    assert run.is_absolute() and run.parent==parent and run.name.startswith(prefix)
    assert len(run.name)>len(prefix) and all(character.isalnum() or character in '-_' for character in run.name)
    assert run==run.resolve(strict=True) and run.is_dir()
    assert not run.is_symlink() and not getattr(run,'is_junction',lambda:False)()
    return identity


def create_native_output(path):
    path=Path(path);assert path.is_absolute()
    native_parent_identity(path.parent)
    assert not path.exists() and not path.is_symlink()
    path.mkdir(exist_ok=False)
    assert path==path.resolve(strict=True) and not getattr(path,'is_junction',lambda:False)()
    return path

class McpProcess:
    """One real stdio proxy process, with schema and identity scoped to this session."""

    def __init__(self, package: Path, python: str, instance: str, client_key: str,
                 env: dict[str, str], agent: str, audit=None):
        if not 1 <= len(client_key) <= 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in client_key):
            raise ValueError("Invalid stable client_key")
        self.package = package
        self.client_key = client_key
        self.agent = agent
        self.instance = instance
        self.audit = audit
        child_env = dict(env)
        child_env["BLENDER_AI_BRIDGE_CLIENT_KEY"] = client_key
        self.process = subprocess.Popen(
            [python, str(package / "mcp_server.py"), "--instance", instance],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=sys.stderr,
            text=True, encoding="utf-8", env=child_env,
        )
        self.counter = 0
        self.closed = False
        self.responses: queue.Queue = queue.Queue()
        self.reader = threading.Thread(target=self._read_stdout, name=f"mcp-stdio-{agent}", daemon=True)
        self.reader.start()
        try:
            initialized = self.request("initialize", {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "s2-package-acceptance", "version": "1"},
            })
            if "error" in initialized:
                raise RuntimeError(initialized["error"])
            self.server_info = initialized.get("result", {}).get("serverInfo", {})
            if not self.server_info.get("version"):
                raise RuntimeError("MCP initialize did not return serverInfo.version")
            assert self.process.stdin is not None
            self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            self.process.stdin.flush()
            self._audit({'method': 'notifications/initialized', 'request_id': None, 'phase': 'sent'})
            listing = self.request("tools/list", {})
            if "error" in listing:
                raise RuntimeError(listing["error"])
            self.tools = {tool.get("name"): tool for tool in listing["result"].get("tools", [])}
        except BaseException:
            # Preserve initialize/tools-list failure if closing this owned proxy also fails.
            try:
                self.close()
            except BaseException as cleanup_exc:
                print(f'MCP initialization cleanup failed: {cleanup_exc!r}', file=sys.stderr)
            raise

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                self.responses.put(json.loads(line))
        except BaseException as exc:
            self.responses.put({"_reader_error": f"{type(exc).__name__}: {exc}"})
        finally:
            self.responses.put(None)

    def _audit(self, event):
        if self.audit is not None:
            self.audit({'agent': self.agent, 'instance_id': self.instance,
                        'proxy_pid': self.process.pid, **event})

    def request(self, method: str, params: dict | None = None) -> dict:
        self.counter += 1
        assert self.process.stdin is not None
        request_id = self.counter
        request = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
        self.process.stdin.write(json.dumps(request, ensure_ascii=True, separators=(",", ":")) + "\n")
        self.process.stdin.flush()
        event = {'method': method, 'request_id': request_id, 'phase': 'sent',
                 'sent_time_ns': time.monotonic_ns()}
        if method == 'tools/call':
            event['tool'] = (params or {}).get('name')
            arguments = (params or {}).get('arguments') or {}
            event['call_identity'] = {k: arguments[k] for k in ('job_id', 'slot_id', 'operation_key') if k in arguments}
        self._audit(event)  # Persist the actual sent call before waiting or asserting.
        deadline = time.monotonic() + 620
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"MCP stdio timeout during {method}, id={request_id}")
            try:
                response = self.responses.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutError(f"MCP stdio timeout during {method}, id={request_id}") from exc
            if response is None:
                raise RuntimeError(f"MCP stdio closed during {method}; exit={self.process.poll()}")
            if "_reader_error" in response:
                raise RuntimeError(f"MCP stdio reader failed: {response['_reader_error']}")
            if response.get("id") == request_id:
                event.update(phase='response', response_time_ns=time.monotonic_ns(),
                             response=safe_mcp_response(method, response))
                self._audit(event)  # Persist the original response before any caller assertion.
                return response

    def call(self, name: str, arguments: dict) -> dict:
        tool = self.tools.get(name)
        if tool is None:
            raise ValueError(f"Tool name was not returned by tools/list: {name}")
        validate_call(tool, arguments)
        return self.request("tools/call", {"name": name, "arguments": arguments})

    def close(self) -> dict:
        if self.closed:
            return {"pid": self.process.pid, "already_closed": True, "exit_code": self.process.poll()}
        self.closed = True
        if self.process.stdin:
            try:
                self.process.stdin.close()
            except OSError:
                pass
        result = {"pid": self.process.pid}
        try:
            try:
                result["exit_code"] = self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                result["terminate_requested"] = True
                self.process.terminate()
                try:
                    result["exit_code"] = self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    result["kill_requested"] = True
                    self.process.kill()
                    result["exit_code"] = self.process.wait(timeout=5)
            result["confirmed_exit"] = self.process.poll() is not None
        finally:
            self.reader.join(timeout=5)
            result["reader_stopped"] = not self.reader.is_alive()
            if result["reader_stopped"] and self.process.stdout:
                self.process.stdout.close()
        return result


def safe_mcp_response(method, response):
    """Keep structured acceptance evidence; never persist transport credentials."""
    def redact(value):
        if isinstance(value, dict):
            return {key: ('[redacted]' if any(word in key.lower() for word in
                    ('token', 'secret', 'authorization', 'client_key', 'password', 'bearer')) else redact(item))
                    for key, item in value.items()}
        if isinstance(value, list):
            return [redact(item) for item in value]
        return value
    if 'error' in response:
        return {'error': redact(response['error'])}
    result = response.get('result') or {}
    if method == 'tools/list':
        names = [tool.get('name') for tool in result.get('tools', [])]
        return {'tool_count': len(names), 'tool_names': names}
    if method == 'initialize':
        return redact({key: result.get(key) for key in ('protocolVersion', 'serverInfo', 'capabilities')})
    return redact({'isError': result.get('isError'), 'structuredContent': result.get('structuredContent')})


def validate_call(tool: dict, arguments: dict) -> None:
    """Check the stable JSON Schema fields that guard request shape."""
    schema = tool.get("inputSchema") or {}
    required = schema.get("required", [])
    missing = [name for name in required if name not in arguments]
    if missing:
        raise ValueError(f"{tool['name']}: missing required fields {missing}")
    properties = schema.get("properties", {})
    if schema.get("additionalProperties") is False:
        extra = sorted(set(arguments) - set(properties))
        if extra:
            raise ValueError(f"{tool['name']}: unknown argument fields {extra}")




def manifest(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob('*')) if p.is_file() and '__pycache__' not in p.parts
            and p.suffix not in {'.pyc', '.pyo'}}


def wait_for(function, timeout=90, label='condition'):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = function()
        if value:
            return value
        time.sleep(0.025)
    raise TimeoutError(label)


def records(path):
    if not path.exists():
        return []
    result = []
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        try:
            result.append(json.loads(line))
        except ValueError:
            pass
    return result


def marker(path, name):
    return next((r for r in records(path) if r.get('marker') == name), None)


class QueueFixture(http.server.ThreadingHTTPServer):
    """Own empty admission queue fixture; never a ComfyUI server or owner queue."""
    daemon_threads = True
    def __init__(self):
        outer = self
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                outer.paths.append(self.path)
                if self.path == '/queue':
                    body = b'{"queue_running":[],"queue_pending":[]}'
                    self.send_response(200)
                elif self.path.startswith('/history/'):
                    body = b'{}'
                    self.send_response(200)
                else:
                    body = b'{}'
                    self.send_response(404)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def do_POST(self):
                outer.post_attempts.append(self.path)
                self.send_error(405, 'Read-only harness queue fixture')
        self.paths, self.post_attempts = [], []
        super().__init__(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.serve_forever, name='native-queue-fixture')
        try:
            self.thread.start()
        except BaseException:
            self.server_close()
            raise
    def close(self):
        try:
            self.shutdown()
        finally:
            try:
                self.server_close()
            finally:
                self.thread.join(timeout=5)
        assert not self.thread.is_alive()


def cleanup_attempt(report, resource, action):
    """Every cleanup action is independent; never replace the original failure."""
    try:
        return action()
    except BaseException as exc:
        report.setdefault('cleanup_errors', []).append({'resource': resource, 'error': repr(exc)})
        report['status'] = 'failed'
        return None


def cleanup_native(report, sessions, hosts, scheduler, monitor_stop, monitor, samples,
                   fixture, package, package_before, report_root, save):
    """Clean only retained handles/fixture lifetimes; persistence is attempted last."""
    def stop_host(host):
        process = host.get('process')
        if process is None:
            return
        try:
            code = process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                code = process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                code = process.wait(timeout=10)
        report['cleanup'].append({'host': host['family'], 'pid': process.pid,
                                  'exit_code': code, 'confirmed_exit': process.poll() is not None})

    try:
        for session in reversed(sessions):
            def close_session(session=session):
                report['cleanup'].append({'proxy': session.agent, **session.close()})
            cleanup_attempt(report, 'proxy:' + session.agent, close_session)
        for host in reversed(hosts):
            label = 'host:' + host['family']
            cleanup_attempt(report, label + ':stop-marker', lambda host=host: (host['base'] / 'stop').touch())
            cleanup_attempt(report, label + ':process', lambda host=host: stop_host(host))
            cleanup_attempt(report, label + ':logfile', host['logfile'].close)
            for fingerprint in ('source-before.json', 'source-check.json', 'source-after.json'):
                def copy_fingerprint(host=host, fingerprint=fingerprint):
                    source = host['base'] / fingerprint
                    if source.exists():
                        shutil.copyfile(source, report_root / (host['family'] + '-' + fingerprint))
                cleanup_attempt(report, label + ':' + fingerprint, copy_fingerprint)
            def read_shutdown(host=host):
                entry = next((c for c in report['cleanup'] if c.get('host') == host['family']), None)
                if entry is not None:
                    entry['shutdown'] = marker(host['logpath'], 'GPU_HOST_STOPPED')
            cleanup_attempt(report, label + ':shutdown-evidence', read_shutdown)
        if scheduler:
            # Orphan exits only through its watchdog; no PID adoption/signals.
            def prove_all_exited():
                def all_exited():
                    scheduler.recover_all()
                    with scheduler._lock():
                        return not scheduler._read()['owners']
                wait_for(all_exited, timeout=90, label='all exact armed lifetimes exited')
                report['all_lifetimes_exit_proven'] = True
            cleanup_attempt(report, 'exact-lifetimes', prove_all_exited)
    finally:
        # These run even after an unexpected cleanup failure or early native setup error.
        try:
            cleanup_attempt(report, 'monitor:stop', monitor_stop.set)
            if monitor is not None:
                cleanup_attempt(report, 'monitor:join', lambda: monitor.join(timeout=5))
            report['monitor_stopped'] = monitor is None or not monitor.is_alive()
            report['ledger_samples'] = samples
        finally:
            try:
                if fixture is not None:
                    cleanup_attempt(report, 'queue-fixture', fixture.close)
                    report['queue_fixture'] = {'get_paths': fixture.paths, 'post_attempts': fixture.post_attempts,
                                               'thread_stopped': not fixture.thread.is_alive()}
            finally:
                def validate_cleanup():
                    report['package_after'] = manifest(package)
                    report['package_unchanged'] = report['package_after'] == package_before
                    queue_ok = fixture is not None and not fixture.post_attempts and not fixture.thread.is_alive()
                    if (not queue_ok or report.get('monitor_error') or not report['package_unchanged']
                            or not report.get('monitor_stopped')):
                        report['status'] = 'failed'
                    if report['status'] == 'passed':
                        shutdown = next(c for c in report['cleanup'] if c.get('host') == 'beta').get('shutdown')
                        if (not report.get('all_lifetimes_exit_proven') or not shutdown
                                or not shutdown['source_unchanged'] or not shutdown['children_exited']
                                or not shutdown['readers_stopped']):
                            report['status'] = 'failed'
                        if any(c.get('proxy') and not (c.get('confirmed_exit') and c.get('reader_stopped'))
                               for c in report['cleanup']):
                            report['status'] = 'failed'
                cleanup_attempt(report, 'final-validation', validate_cleanup)
                # If the filesystem itself refuses persistence, retain the original exception.
                cleanup_attempt(report, 'report-persistence', save)
                if any(e['resource'] == 'report-persistence' for e in report.get('cleanup_errors', [])):
                    print('Native report persistence failed: ' + repr(report['cleanup_errors']), file=sys.stderr)


def make_env(base, shared, discovery, endpoint):
    env = {k: v for k, v in os.environ.items() if not k.startswith('BLENDER_AI_BRIDGE_')}
    paths = {
        'BLENDER_USER_CONFIG': 'config', 'BLENDER_USER_SCRIPTS': 'scripts',
        'BLENDER_USER_DATAFILES': 'datafiles', 'BLENDER_USER_EXTENSIONS': 'extensions',
        'APPDATA': 'appdata', 'LOCALAPPDATA': 'localappdata', 'USERPROFILE': 'userprofile',
        'BLENDER_AI_BRIDGE_CANDIDATE_ROOT': 'candidate-data', 'BLENDER_AI_BRIDGE_SLOT_ROOT': 'slot-data',
        'BLENDER_AI_BRIDGE_OPERATIONS_LOG': 'operations/operations.jsonl',
        'TEMP': 'tmp', 'TMP': 'tmp', 'TMPDIR': 'tmp',
    }
    created_directories = set()
    for key, rel in paths.items():
        path = base / rel
        directory = path.parent if path.suffix == '.jsonl' else path
        # TEMP/TMP/TMPDIR deliberately share one fresh owned directory. Reuse
        # only duplicates created by this call; pre-existing directories still fail.
        if directory not in created_directories:
            directory.mkdir(parents=True, exist_ok=False)
            created_directories.add(directory)
        env[key] = str(path)
    env.update(BLENDER_AI_BRIDGE_SHARED_GPU_ROOT=str(shared),
               BLENDER_AI_BRIDGE_DISCOVERY_DIR=str(discovery),
               BLENDER_BRIDGE_COMFY_URL=endpoint, PYTHONDONTWRITEBYTECODE='1')
    config = {'version': 1, 'slot_storage_root': str(base / 'slot-data'), 'max_slots': 4,
              'reservation_mb': 1024, 'safety_mb': 2048, 'watchdog_seconds': 15,
              'max_image_files': 128, 'max_image_bytes': 1073741824}
    (base / 'config/blender_ai_bridge_slots.json').write_text(json.dumps(config), encoding='utf-8')
    return env


def portable_modules(package):
    """Import only no-bpy ledger/proof modules from the exact package under test."""
    namespace = '_shared_native_' + uuid.uuid4().hex
    module = types.ModuleType(namespace)
    module.__path__ = [str(package / 'tools')]
    sys.modules[namespace] = module
    return (importlib.import_module(namespace + '.gpu_scheduler'),
            importlib.import_module(namespace + '.gpu_worker'))


def data(session, name, **arguments):
    raw = session.call(name, arguments)
    if 'error' in raw:
        raise AssertionError(raw['error'])
    result = raw['result']
    structured = result.get('structuredContent')
    assert structured and structured.get('status') == 'complete', (name, structured)
    assert not result.get('isError'), (name, structured)
    return structured['data']


def render_spec(key, views=1):
    return {'operation_key': key, 'width': 256, 'height': 256, 'samples': 16,
            'engine': 'BLENDER_EEVEE', 'lighting_preset': 'studio',
            'views': [{'generated_camera': {'projection': 'ORTHO', 'target': [3.25, 0, 0],
                                            'direction': [4, -6, 3], 'ortho_scale': 8}}] * views}


def verify_images(job, work):
    artifacts = job['result']['artifacts']
    images = [item for item in artifacts if item['kind'] == 'view']
    assert images, job
    proof = []
    for item in images:
        path = Path(item['path']).resolve()
        assert path.is_relative_to(work)
        raw = path.read_bytes()
        assert raw[:8] == b'\x89PNG\r\n\x1a\n'
        dimensions = struct.unpack('>II', raw[16:24])
        assert dimensions == (256, 256), dimensions
        digest = hashlib.sha256(raw).hexdigest()
        assert digest == item['sha256'] and len(raw) == item['size_bytes']
        proof.append({'path': str(path), 'sha256': digest, 'dimensions': dimensions})
    return proof


def checkpoint(base):
    target = base / 'source-check.json'
    target.unlink(missing_ok=True)
    (base / 'fingerprint-request').touch()
    wait_for(target.exists, label='source fingerprint checkpoint')
    assert target.read_bytes() == (base / 'source-before.json').read_bytes()


def prepare_package(args, report_root):
    if args.zip:
        package = report_root / 'package/blender_ai_bridge'
        package.mkdir(parents=True, exist_ok=False)
        expected = {}
        with zipfile.ZipFile(args.zip) as archive:
            for item in archive.infolist():
                p = Path(item.filename)
                assert not p.is_absolute() and '..' not in p.parts and '\\' not in item.filename
                assert not (item.external_attr >> 16) & 0o170000 == 0o120000
                if item.is_dir() or (p.parts and p.parts[0] == 'docs'):
                    continue
                expected[p.as_posix()] = hashlib.sha256(archive.read(item)).hexdigest()
                archive.extract(item, package)
        assert expected == manifest(package)
        digest = hashlib.sha256(args.zip.read_bytes()).hexdigest()
    else:
        package = args.addon_root.resolve()
        assert package.name == 'blender_ai_bridge', '--addon-root is the flat package directory'
        digest = None
    assert (package / 'mcp_server.py').is_file() and (package / 'blender_manifest.toml').is_file()
    version = tomllib.loads((package / 'blender_manifest.toml').read_text(encoding='utf-8'))['version']
    if args.expected_version:
        assert args.expected_version == version
    if args.expected_zip_sha256:
        assert digest == args.expected_zip_sha256.lower()
    return package, version, digest


def selfcheck():
    """No Blender/process/GPU startup. Validate plan invariants and argument shape."""
    assert render_spec('test')['views'][0]['generated_camera']['projection'] == 'ORTHO'
    assert FLAGS == ['--background', '--factory-startup', '--disable-autoexec', '--python-exit-code', '1']
    validate_call({'name': 'x', 'inputSchema': {'required': ['a'], 'properties': {'a': {}},
                                             'additionalProperties': False}}, {'a': 1})
    try:
        validate_call({'name': 'x', 'inputSchema': {'required': ['a']}}, {})
    except ValueError:
        pass
    else:
        raise AssertionError('Missing-field check failed')
    with tempfile.TemporaryDirectory(prefix='shared-gpu-env-selfcheck-', dir=r'F:\Temp') as temporary:
        fresh = Path(temporary).resolve()
        assert fresh.parent == Path(r'F:\Temp').resolve()
        assert fresh.name.startswith('shared-gpu-env-selfcheck-')
        base = fresh / 'alpha'
        base.mkdir(exist_ok=False)
        env = make_env(base, fresh / 'shared', fresh / 'discovery', 'http://127.0.0.1:1')
        profiles = ('BLENDER_USER_CONFIG', 'BLENDER_USER_SCRIPTS', 'BLENDER_USER_DATAFILES',
                    'BLENDER_USER_EXTENSIONS', 'APPDATA', 'LOCALAPPDATA', 'USERPROFILE')
        assert len({env[key] for key in profiles}) == 7
        assert all(Path(env[key]).is_dir() and Path(env[key]).is_relative_to(base) for key in profiles)
        assert env['TEMP'] == env['TMP'] == env['TMPDIR'] == str(base / 'tmp')
        assert Path(env['TEMP']).is_dir()
    print('SHARED_GPU_NATIVE_SELFCHECK_OK (CPU-only; real fresh make_env + 7 profiles + temp aliases; native gates unrun)')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--zip', type=Path)
    source.add_argument('--addon-root', type=Path)
    parser.add_argument('--blender', type=Path,
                        default=Path(r'C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe'))
    parser.add_argument('--python', default=sys.executable)
    parser.add_argument('--expected-version')
    parser.add_argument('--expected-zip-sha256')
    parser.add_argument('--selfcheck', action='store_true')
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--allow-native-gpu-window', action='store_true',
                        help='Only pass after root review PASS and explicit native GPU window')
    args = parser.parse_args()
    if args.selfcheck:
        return selfcheck()
    if not (args.zip or args.addon_root):
        parser.error('Choose --zip or --addon-root')
    if not args.prepare_only and not args.allow_native_gpu_window:
        parser.error('Native execution requires --allow-native-gpu-window after review PASS')
    identifier = time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:10]
    report_root = ARTIFACTS / identifier
    report_root.mkdir(parents=True, exist_ok=False)
    package, version, digest = prepare_package(args, report_root)
    package_before = manifest(package)
    work = Path(r'F:\Temp') / ('shared-gpu-native-' + identifier)
    report = {'version': version, 'package': str(package), 'zip_sha256': digest,
              'package_before': package_before, 'work_root': str(work), 'report_root': str(report_root),
              'scope': 'synthetic isolated fixture; no owner profile or live Comfy workflow',
              'status': 'prepared', 'native_run': False, 'cleanup': [], 'calls': []}
    report_path = report_root / 'report.json'
    def save():
        report_path.write_text(json.dumps(report, indent=2), encoding='utf-8')
    def record_call(event):
        identity = (event['agent'], event['request_id'], event['method'])
        existing = next((item for item in report['calls']
                         if (item['agent'], item['request_id'], item['method']) == identity), None)
        if existing is None:
            report['calls'].append(dict(event))
        else:
            existing.update(event)
        counts = {'requests': 0, 'notifications': 0, 'tool_calls': 0, 'responses': 0,
                  'by_tool': {}, 'by_agent': {}}
        for item in report['calls']:
            category = 'notifications' if item['request_id'] is None else 'requests'
            counts[category] += 1
            counts['responses'] += item['phase'] == 'response'
            counts['by_agent'][item['agent']] = counts['by_agent'].get(item['agent'], 0) + 1
            if item['method'] == 'tools/call':
                counts['tool_calls'] += 1
                counts['by_tool'][item['tool']] = counts['by_tool'].get(item['tool'], 0) + 1
        report['mcp_counts'] = counts
        save()
    save()
    if args.prepare_only:
        print(json.dumps({'report': str(report_path), 'native_run': False, 'status': 'prepared'}))
        return 0
    report['native_run'] = True
    discovery = work / 'discovery'
    shared = work / 'shared-gpu'
    hosts, sessions, slots = [], [], []
    scheduler = None
    monitor_stop = threading.Event()
    monitor = None
    fixture = None
    samples = []
    try:
        work.mkdir(parents=True, exist_ok=False)
        discovery.mkdir()
        fixture = QueueFixture()
        endpoint = 'http://127.0.0.1:' + str(fixture.server_address[1])
        for family in ('alpha', 'beta'):
            base = work / family
            base.mkdir()
            env = make_env(base, shared, discovery, endpoint)
            command = [str(args.blender.resolve()), *FLAGS, '--python',
                       str(ROOT / 'tests/shared_gpu_host_blender.py'), '--', str(base), str(package)]
            logfile = (report_root / (family + '-host.log')).open('w', encoding='utf-8')
            host = {'family': family, 'base': base, 'env': env, 'process': None,
                    'logfile': logfile, 'logpath': report_root / (family + '-host.log'), 'command': command}
            hosts.append(host)  # Own the logfile even if Popen fails during early setup.
            process = subprocess.Popen(command, cwd=base, env=env, stdout=logfile,
                                       stderr=subprocess.STDOUT, creationflags=0x08000000 if os.name == 'nt' else 0)
            host['process'] = process
            def ready():
                found = marker(host['logpath'], 'GPU_HOST_READY')
                if not found and process.poll() is not None:
                    raise RuntimeError(f'{family} host exited {process.returncode}: {host["logpath"]}')
                return found
            host['ready'] = wait_for(ready, label=family + ' host ready')
            key = 'native-' + family + '-' + uuid.uuid4().hex
            client = McpProcess(package, args.python, host['ready']['instance_id'], key, env, family, audit=record_call)
            sessions.append(client)
            host.update(client=client, key=key)
        for field in ('pid', 'port', 'instance_id'):
            assert hosts[0]['ready'][field] != hosts[1]['ready'][field], field
        assert hosts[0]['ready']['gpu_identity']['family_epoch'] != hosts[1]['ready']['gpu_identity']['family_epoch']
        report['hosts'] = [{**h['ready'], 'command': h['command'], 'profile': str(h['base'])} for h in hosts]
        sg, gw = portable_modules(package)
        scheduler = sg.Scheduler(shared)  # Only join the existing verified initialized root.
        samples = []
        def observe():
            try:
                while not monitor_stop.wait(0.01):
                    with scheduler._lock():
                        document = scheduler._read()
                        receipts = [scheduler._receipt(p.stem) for p in sorted((shared / 'archive').glob('*.json'))]
                    active = list(document['records'].values())
                    assert sum(r['state'] in sg.BLOCKING for r in active) <= 1, active
                    samples.append({'time_ns': time.monotonic_ns(), 'archive_count': document['archive_count'], 'records': active, 'receipts': receipts})
            except BaseException as exc:
                report['monitor_error'] = repr(exc)
        monitor = threading.Thread(target=observe, name='native-ledger-observer')
        monitor.start()
        for host in hosts:
            opened = data(host['client'], 'slot_open', source='live', label='native-' + host['family'],
                          ttl_minutes=10, gui=False, operation_key='open-' + identifier)
            sid = opened['slot']['slot_id']
            def running():
                value = next(r for r in data(host['client'], 'slot_list', limit=20)['slots'] if r['slot_id'] == sid)
                assert value['state'] not in {'failed', 'crashed'}, value
                return value if value['state'] == 'ready' and value.get('instance_id') else None
            slot = wait_for(running, timeout=120, label='slot ready')
            assert slot['slot_owner_client_key'] == host['key']
            child = McpProcess(package, args.python, slot['instance_id'], host['key'], host['env'], host['family']+'-child', audit=record_call)
            sessions.append(child)
            slots.append({'host': host, 'slot': slot, 'client': child})
        assert len({s['slot']['pid'] for s in slots} | {h['ready']['pid'] for h in hosts}) == 4
        # Hold alpha in a real multi-view batch, then cancel beta's actual GLOBAL queued ticket.
        alpha_spec = render_spec('render-0', views=24)
        first_job = data(slots[0]['client'], 'render_views', **alpha_spec)['job']
        def alpha_running():
            with scheduler._lock():
                document = scheduler._read()
            return next((r for r in document['records'].values()
                         if r['identity']['task_id'] == first_job['job_id'] and r['state'] == 'running'), None)
        alpha_record = wait_for(alpha_running, timeout=90, label='alpha actual activation')
        cancelled = data(slots[1]['client'], 'render_views', **render_spec('queued-cancel'))['job']
        def queued_cancel():
            with scheduler._lock():
                document = scheduler._read()
            return next((r for r in document['records'].values()
                         if r['identity']['task_id'] == cancelled['job_id'] and r['state'] == 'queued'), None)
        cancel_record = wait_for(queued_cancel, timeout=15, label='actual globally queued cancel')
        assert cancel_record['sequence'] > alpha_record['sequence']
        cancel_response = data(slots[1]['client'], 'slot_job_cancel', job_id=cancelled['job_id'])
        report['queued_cancel_response'] = safe_mcp_response('tools/call', {
            'result': {'structuredContent': {'status': 'complete', 'data': cancel_response}}})
        save()  # Original family response must survive even if the next assertion fails.
        assert cancel_response['job']['job_id'] == cancelled['job_id'], cancel_response
        assert cancel_response['job']['state'] in {'cancelled', 'cancelling'}, cancel_response
        assert cancel_response['job']['cancel_requested'], cancel_response
        def cancellation_terminal():
            job = data(slots[1]['client'], 'slot_job_status', job_id=cancelled['job_id'])['job']
            assert job['job_id'] == cancelled['job_id'], job
            if job['state'] in {'failed', 'crashed', 'completed'}:
                raise AssertionError(job)
            return job if job['state'] == 'cancelled' else None
        terminal_cancel = wait_for(cancellation_terminal, timeout=30, label='same queued job terminal cancellation')
        cancel_receipt = scheduler._receipt(scheduler.task_key(cancel_record['identity']))
        report['queued_cancel_terminal'] = {'job': terminal_cancel, 'receipt': cancel_receipt}
        save()
        assert cancel_receipt and cancel_receipt['state'] == 'cancelled'
        assert not any(r['identity']['task_id'] == cancelled['job_id'] and r['state'] in {'offered', 'running'}
                       for sample in samples for r in sample['records']), 'Queued cancellation activated globally'
        beta_spec = render_spec('render-1', views=8)
        second_job = data(slots[1]['client'], 'render_views', **beta_spec)['job']
        jobs = [first_job, second_job]
        specs = [alpha_spec, beta_spec]
        completed = []
        for index, slot in enumerate(slots[:2]):
            def terminal():
                job = data(slot['client'], 'slot_job_status', job_id=jobs[index]['job_id'])['job']
                return job if job['state'] in {'completed', 'failed', 'cancelled', 'crashed'} else None
            job = wait_for(terminal, timeout=240, label='render terminal')
            assert job['state'] == 'completed', job
            images = verify_images(job, work)
            replay = data(slot['client'], 'render_views', **specs[index])['job']
            assert replay['job_id'] == job['job_id'] and replay['state'] == 'completed'
            completed.append({'job': job, 'images': images})
        # Family HTTP status times bracket extra control IO; global receipts carry exclusion proof.
        running_sequences = []
        for sample in samples:
            for record in sample['records']:
                if record['state'] == 'running' and record['sequence'] not in running_sequences:
                    running_sequences.append(record['sequence'])
        assert running_sequences == sorted(running_sequences), running_sequences
        assert len(running_sequences) >= 2, 'Both actual activations must be observed'
        assert all(a['archive_count'] <= b['archive_count'] for a, b in zip(samples, samples[1:]))
        for item in completed:
            matching = [r for sample in samples for r in sample['records']
                        if r['identity']['task_id'] == item['job']['job_id']]
            assert matching
            identity = matching[0]['identity']
            receipt = scheduler._receipt(scheduler.task_key(identity))
            assert receipt and receipt['state'] == 'finished'
            item['global_receipt'] = receipt
            item['global_sequence'] = matching[0]['sequence']
        assert completed[0]['global_sequence'] < cancel_record['sequence'] < completed[1]['global_sequence']
        assert completed[0]['global_receipt']['archive_sequence'] < completed[1]['global_receipt']['archive_sequence']
        beta_active = [sample for sample in samples if any(
            r['identity']['task_id'] == jobs[1]['job_id'] and r['state'] == 'running' for r in sample['records'])]
        assert beta_active and all(any(receipt['identity'] == completed[0]['global_receipt']['identity'] and
                                      receipt['state'] == 'finished' for receipt in sample['receipts'])
                                   for sample in beta_active)
        # Idempotent replay returned the exact completed jobs; only one terminal receipt and
        # the original immutable image set exist for each actual global task.
        report['exclusion_evidence'] = 'signed running-state samples plus earlier finished receipt at every observed beta activation; family HTTP timestamps are diagnostic only'
        report['activation_sequences'] = running_sequences
        report['completed'] = completed
        report['queued_cancel'] = {'job_id': cancelled['job_id'], 'sequence': cancel_record['sequence'], 'receipt': cancel_receipt}
        for host in hosts:
            checkpoint(host['base'])
        # Private publication via actual MCP; source remains unsaved and byte-identical fingerprint.
        output = hosts[1]['base'] / 'publication.blend'
        published = data(slots[1]['client'], 'slot_publish', output_path=str(output), operation_key='publish-private', objects=['S2Cube'])
        assert output.is_file()
        assert hashlib.sha256(output.read_bytes()).hexdigest() == published['sha256']
        report['publication'] = {'path': str(output), 'sha256': published['sha256']}
        # Crash only the retained alpha coordinator handle while its own child is activated.
        crash_job = data(slots[0]['client'], 'render_views', **render_spec('coordinator-loss', views=24))['job']
        def activated():
            with scheduler._lock():
                document = scheduler._read()
            return next((r for r in document['records'].values()
                         if r['identity']['task_id'] == crash_job['job_id'] and r['state'] == 'running'), None)
        running_record = wait_for(activated, timeout=90, label='actual child GPU activation before coordinator loss')
        identity = {k: running_record['identity'][k] for k in ('family_epoch', 'worker_epoch')}
        # Recovery must not clear the still-locked exact worker lifetime, before or after parent death.
        assert scheduler.recover(identity) == {'exit_proven': False}
        hosts[0]['process'].terminate()
        hosts[0]['process'].wait(timeout=15)
        assert hosts[0]['process'].poll() is not None
        parent_recovered = scheduler.recover(hosts[0]['ready']['gpu_identity'])
        assert parent_recovered['exit_proven']
        with scheduler._lock():
            after_loss = scheduler._read()
        worker_key = scheduler.owner_key(identity)
        owner = after_loss['owners'].get(worker_key)
        assert owner is not None
        proof = gw.prove_lifetime_exit(shared / 'lifetimes' / (worker_key + '.lock'), owner['lifetime_identity'], identity)
        alive_after_loss = proof is None
        if proof:
            proof.close()
        assert alive_after_loss, 'Orphan contention requires an actually live original worker'
        # Submit the peer BEFORE waiting for the orphan's finish/exit. Reject an
        # inconclusive setup if the original task has already released its GPU ticket.
        original_key = scheduler.task_key(running_record['identity'])
        with scheduler._lock():
            original = scheduler._read()['records'].get(original_key)
            assert original and original['state'] == 'running'
            assert scheduler._receipt(original_key) is None
        assert scheduler.recover(identity) == {'exit_proven': False}
        assert hosts[0]['process'].poll() is not None
        peer = data(slots[1]['client'], 'render_views', **render_spec('healthy-peer-during-orphan'))['job']
        contention_samples = []
        def peer_queued_behind_orphan():
            with scheduler._lock():
                document = scheduler._read()
                receipt = scheduler._receipt(original_key)
            original = document['records'].get(original_key)
            queued = next((r for r in document['records'].values()
                           if r['identity']['task_id'] == peer['job_id']), None)
            assert receipt is None, 'Original ended before queued contention could be observed'
            assert original and original['state'] == 'running', original
            if queued:
                assert queued['state'] == 'queued', queued
                return queued
        queued_peer = wait_for(peer_queued_behind_orphan, timeout=15, label='peer queued behind live orphan')
        assert scheduler.recover(identity) == {'exit_proven': False}
        # Global finish releases exclusion even when the child is still alive.
        # Otherwise only recover()'s exact immutable lifetime-file proof may release it.
        def original_terminal_with_contention():
            with scheduler._lock():
                document = scheduler._read()
                receipt = scheduler._receipt(original_key)
            peer_record = next((r for r in document['records'].values()
                                if r['identity']['task_id'] == peer['job_id']), None)
            contention_samples.append({'time_ns': time.monotonic_ns(), 'original_receipt': receipt,
                                       'peer_record': peer_record})
            if receipt:
                assert receipt['state'] in {'finished', 'exit_proven'}, receipt
                return {'task_receipt': receipt, 'recovery': scheduler.recover(identity)}
            assert peer_record and peer_record['state'] == 'queued', peer_record
            recovery = scheduler.recover(identity)
            if recovery['exit_proven']:
                receipt = scheduler._receipt(original_key)
                assert receipt and receipt['state'] in {'finished', 'exit_proven'}, receipt
                return {'recovery': recovery, 'task_receipt': receipt}
        loss = wait_for(original_terminal_with_contention, timeout=90, label='original global finish or exact exit proof')
        report['coordinator_loss'] = {'record': running_record, 'worker_alive_after_loss': alive_after_loss,
                                      'alive_recovery_refused': True, 'queued_peer': queued_peer,
                                      'contention_samples': contention_samples, **loss}
        checkpoint(hosts[1]['base'])
        def peer_terminal():
            job = data(slots[1]['client'], 'slot_job_status', job_id=peer['job_id'])['job']
            return job if job['state'] in {'completed', 'failed', 'cancelled', 'crashed'} else None
        peer = wait_for(peer_terminal, timeout=120)
        assert peer['state'] == 'completed', peer
        # Audit observer samples too, including intervals between control-plane polls.
        peer_observed_running = False
        for sample in samples:
            for record in sample['records']:
                if record['identity']['task_id'] == peer['job_id'] and record['state'] == 'running':
                    peer_observed_running = True
                    assert any(r and r['identity'] == running_record['identity']
                               and r['state'] in {'finished', 'exit_proven'} for r in sample['receipts']), sample
        assert peer_observed_running, 'Peer actual global activation was not observed'
        report['peer_after_loss'] = {'job': peer, 'images': verify_images(peer, work),
                                     'same_queued_job': peer['job_id'] == queued_peer['identity']['task_id']}
        assert report['peer_after_loss']['same_queued_job']
        # Normal family child close goes through MCP and original parent's retained Popen lifecycle.
        for slot in slots[1:]:
            if slot['host']['process'].poll() is None:
                data(slot['host']['client'], 'slot_close', slot_id=slot['slot']['slot_id'],
                     operation_key='close-' + slot['slot']['slot_id'], cleanup=False)
        report.update(native_run=True, status='passed')
    except BaseException as exc:
        report.update(status='failed', error=f'{type(exc).__name__}: {exc}')
        raise
    finally:
        cleanup_native(report, sessions, hosts, scheduler, monitor_stop, monitor, samples,
                       fixture, package, package_before, report_root, save)
    print(json.dumps({'report': str(report_path), 'status': report['status'], 'work_root': str(work)}))
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
