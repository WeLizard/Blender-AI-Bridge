# SPDX-License-Identifier: GPL-3.0-or-later
"""R0 conformance audit: compare live tool schemas with tools_contract.json."""

from __future__ import annotations

import json
import argparse
import hashlib
import importlib.util
import os
import sys
import time
from pathlib import Path

from jsonschema import Draft202012Validator

PROJECT = Path(__file__).resolve().parents[1]
_TRANSPORT = None
_TRACE = []
_CURRENT_PHASE = "metadata"
_FIXTURE_PHASES = None
_REPORT_FILE = None
_REPORT_STATE = {}
_REPORT_IO_ERROR = None


def _write_report_checkpoint(complete=False):
    """Atomically persist a public UTF-8 report checkpoint when requested."""
    if _REPORT_FILE is None:
        return
    path = Path(_REPORT_FILE)
    payload = safe_public(_REPORT_STATE)
    payload["report_complete"] = bool(complete)
    if not complete:
        payload["ok"] = False
    temporary = path.with_name(path.name + ".%s.%s.tmp" % (os.getpid(), time.time_ns()))
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _emit_final_report(report, exit_code):
    """Write final UTF-8 evidence before emitting ASCII-safe stdout JSON."""
    global _REPORT_STATE
    report["report_complete"] = report.get("report_complete") is True
    _REPORT_STATE = report
    try:
        _write_report_checkpoint(complete=report["report_complete"])
    except Exception as exc:
        print("CONFORMANCE_REPORT_WRITE_FAILED: %s" % type(exc).__name__, file=sys.stderr)
        return 1
    serialized = json.dumps(safe_public(report), ensure_ascii=True, indent=2)
    try:
        print(serialized, flush=True)
        print("CONFORMANCE_OK" if exit_code == 0 else "CONFORMANCE_FAIL", flush=True)
    except (BrokenPipeError, OSError, UnicodeError) as exc:
        print("CONFORMANCE_STDOUT_FAILED: %s" % type(exc).__name__, file=sys.stderr)
        return 1
    return exit_code

PACKAGE = PROJECT / "docs" / "agent_eyes_package" / "Agent_Eyes_Blender_2026-10-21"
SPEC = PACKAGE / "specs" / "tools_contract.json"
OBSERVATION_SCHEMA = PACKAGE / "specs" / "observation.schema.json"
IGNORE = {"description", "$schema", "title"}


def canonical(value, key=""):
    if isinstance(value, dict):
        result = {}
        for name, item in value.items():
            if name in IGNORE:
                continue
            result[name] = canonical(item, name)
        return result
    if isinstance(value, list):
        items = [canonical(item, key) for item in value]
        if key in {"required", "enum"}:
            items = sorted(items, key=lambda item: json.dumps(item, sort_keys=True))
        return items
    return value


def schema_diff(expected, actual, path="", out=None):
    out = out if out is not None else []
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(set(expected) | set(actual)):
            child = f"{path}.{key}" if path else key
            if key not in expected:
                out.append({"path": child, "expected": "<absent>", "actual": actual[key]})
            elif key not in actual:
                out.append({"path": child, "expected": expected[key], "actual": "<absent>"})
            else:
                schema_diff(expected[key], actual[key], child, out)
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            out.append({"path": path, "expected": expected, "actual": actual})
            return out
        for index, (left, right) in enumerate(zip(expected, actual)):
            schema_diff(left, right, f"{path}[{index}]", out)
    elif expected != actual:
        out.append({"path": path, "expected": expected, "actual": actual})
    return out


class FixtureBlocked(RuntimeError):
    pass


def safe_public(value, depth=0):
    """Bounded public evidence only: never transport objects, private keys or encoded images."""
    if depth > 16:return {'omitted':'depth_limit'}
    if isinstance(value,dict):
        if value.get('type')=='image':
            if 'data' not in value and 'encoded_sha256' in value:return {key:value[key] for key in ('type','mimeType','encoded_length','encoded_sha256') if key in value}
            encoded=str(value.get('data','')).encode()
            return {'type':'image','mimeType':value.get('mimeType'),'encoded_length':len(encoded),'encoded_sha256':hashlib.sha256(encoded).hexdigest()}
        if value.get('type')=='text':
            if 'text' not in value and 'text_sha256' in value:return {key:value[key] for key in ('type','text_length','text_sha256') if key in value}
            text=str(value.get('text','')).encode()
            return {'type':'text','text_length':len(text),'text_sha256':hashlib.sha256(text).hexdigest()}
        denied={'credential','token','lease_token','authorization','_meta','_bridge_private','acquire_nonce','client_object','transport','_transport',
                'blender_ai_bridge/write_context','blender_ai_bridge/acquire_nonce'}
        result={}
        for key,item in list(value.items())[:256]:
            if str(key).lower() in denied:continue
            if str(key).lower() in {'base64','b64','image_data','encoded_data'} or str(key).lower().endswith('_base64'):
                data=str(item).encode();result[str(key)+'_summary']={'length':len(data),'sha256':hashlib.sha256(data).hexdigest()}
            else:result[str(key)]=safe_public(item,depth+1)
        return result
    if isinstance(value,(list,tuple)):return [safe_public(item,depth+1) for item in value[:256]]
    if isinstance(value,str) and (value.startswith('data:') or len(value)>4096):
        return {'omitted':'encoded_or_long_string','length':len(value),'sha256':hashlib.sha256(value.encode()).hexdigest()}
    if value is None or isinstance(value,(str,int,float,bool)):return value
    return {'omitted_object_type':type(value).__name__}


def rpc(port, token, method, params=None, request_id=1, timeout=60):
    global _REPORT_IO_ERROR
    if _TRANSPORT is None:raise RuntimeError("OWNED_HOST_REQUIRED: pass --credential-file for an isolated conformance host")
    params=params or {};tool=params.get('name') if method=='tools/call' else method
    try:
        result=_TRANSPORT.forward({"jsonrpc":"2.0","id":request_id,"method":method,"params":params})
    except Exception as exc:
        _TRACE.append({'phase':_CURRENT_PHASE,'tool':tool,'request_id':request_id,'time':time.time(),'exception_type':type(exc).__name__})
        try:_write_report_checkpoint()
        except Exception as report_exc:_REPORT_IO_ERROR=type(report_exc).__name__
        raise
    # Store BEFORE any fixture/domain check. Text/image payloads are digests; the
    # original public structured envelope/errors remain available for diagnosis.
    _TRACE.append({'phase':_CURRENT_PHASE,'tool':tool,'request_id':request_id,'time':time.time(),'isError':bool(result.get('isError')),'response':safe_public(result)})
    try:_write_report_checkpoint()
    except Exception as exc:
        _REPORT_IO_ERROR=type(exc).__name__
        raise
    return {"jsonrpc":"2.0","id":request_id,"result":result}


def authenticated_host_identity(proxy,transport,credential):
    record=transport.record_or_discover()
    status,data=proxy.local_request(record,'GET','/health',headers=transport._identity_headers(),timeout=3)
    if status!=200:raise FixtureBlocked('Authenticated fixture health unavailable')
    try:health=json.loads(data)
    except (ValueError,UnicodeError):raise FixtureBlocked('Authenticated fixture health malformed') from None
    if (not isinstance(health,dict) or any(health.get(key)!=credential.get(key) for key in ('host_epoch','instance_id','port'))
            or type(health.get('pid')) is not int or health['pid']<=0):
        raise FixtureBlocked('Authenticated fixture health target changed')
    _TRACE.append({'phase':'metadata','tool':'authenticated_health','time':time.time(),'isError':False,'response':safe_public(health)})
    return {key:health[key] for key in ('host_epoch','instance_id','pid')}


class FixturePassBarrier:
    """Operational OWN GUI timer-pass barrier, never an authenticated lifetime proof."""
    def __init__(self,path,identity,clock=time.monotonic,sleeper=time.sleep,timeout=3,max_attempts=150):
        self.path=Path(path);self.identity=dict(identity);self.clock=clock;self.sleeper=sleeper
        if set(identity)!={'host_epoch','instance_id','pid'} or type(identity.get('pid')) is not int or identity['pid']<=0:
            raise FixtureBlocked('Authenticated fixture host identity required')
        self.timeout=timeout;self.max_attempts=max_attempts;self.pid=identity['pid'];self.last_counter=None;self.seen=False
        if not self.path.is_absolute():raise FixtureBlocked('OWN absolute fixture pass path required')
        self.parent=self.path.parent.resolve(strict=True)
        if self.path.parent!=self.parent or self.path.parent.is_symlink() or getattr(self.path.parent,'is_junction',lambda:False)():
            raise FixtureBlocked('Fixture pass parent redirect')
        stat=self.parent.stat();self.parent_identity=(stat.st_dev,stat.st_ino)

    def read(self):
        try:stat=self.path.parent.stat()
        except OSError as exc:raise FixtureBlocked('Fixture pass parent unavailable') from exc
        if self.path.parent.resolve()!=self.parent or (stat.st_dev,stat.st_ino)!=self.parent_identity or self.path.is_symlink() or getattr(self.path,'is_junction',lambda:False)():
            raise FixtureBlocked('Fixture pass parent/path replaced')
        try:
            with self.path.open('rb') as handle:raw=handle.read(4097)
        except OSError as exc:raise FixtureBlocked('Fixture pass unavailable') from exc
        if len(raw)>4096:raise FixtureBlocked('Fixture pass exceeds byte bound')
        try:value=json.loads(raw)
        except (ValueError,UnicodeError):raise FixtureBlocked('Fixture pass malformed') from None
        required={'host_epoch','instance_id','pid','counter'}
        if not isinstance(value,dict) or not required<=set(value) or set(value)-required-{'stopped'}:raise FixtureBlocked('Fixture pass malformed fields')
        if any(value.get(key)!=expected for key,expected in self.identity.items()):raise FixtureBlocked('Fixture pass wrong host')
        if type(value['pid']) is not int or value['pid']<=0 or (self.pid is not None and value['pid']!=self.pid):raise FixtureBlocked('Fixture pass PID identity changed')
        if type(value['counter']) is not int or value['counter']<0:raise FixtureBlocked('Fixture pass invalid counter')
        if self.last_counter is not None and value['counter']<self.last_counter:raise FixtureBlocked('Fixture pass counter regressed')
        if value.get('stopped'):raise FixtureBlocked('Fixture host stopped')
        self.pid=value['pid'];self.last_counter=value['counter'];self.seen=True
        return value

    def wait_next(self):
        # This baseline read occurs AFTER the prior RPC reply, not before it.
        baseline=self.read()['counter'];deadline=self.clock()+self.timeout
        for _ in range(self.max_attempts):
            value=self.read()
            if value['counter']>baseline:return value
            if self.clock()>=deadline:break
            self.sleeper(.02)
        raise FixtureBlocked('Fixture pass advance deadline exceeded')


class FixtureLeases:
    def __init__(self,pass_barrier,stable_passes=2,max_settle=6):
        self.barrier=pass_barrier;self.stable_passes=stable_passes;self.max_settle=max_settle
        self.owner=None;self.lease=None;self.target=None;self.serial=0

    def control(self,name,arguments=None):
        self.serial+=1
        result=rpc(None,None,'tools/call',{'name':name,'arguments':arguments or {}},'fixture-'+str(self.serial))['result']
        if result.get('isError'):raise FixtureBlocked('Fixture control refused: '+name)
        public=result.get('structuredContent')
        if not isinstance(public,dict):raise FixtureBlocked('Fixture control has no public receipt: '+name)
        return public

    def cleanup(self):
        status=self.control('write_lease_status')
        if status.get('state')=='free':self.lease=None;return
        if status.get('state')!='active' or status.get('inflight',0):raise FixtureBlocked('Fixture refuses draining/inflight lease handoff')
        keys=('lease_id','principal_id','host_epoch','document_epoch','scene_id')
        if self.lease is None or any(status.get(key)!=self.lease.get(key) for key in keys):raise FixtureBlocked('Fixture refuses foreign/changed lease release')
        released=self.control('write_lease_release')
        if released.get('state')!='free':raise FixtureBlocked('Fixture lease did not finish')
        self.lease=None

    def begin(self):
        self.cleanup();previous=None;stable=0;context=None
        for _ in range(self.max_settle):
            marker=self.barrier.wait_next()
            _TRACE.append({'phase':_CURRENT_PHASE,'kind':'actual_fixture_control_pass','time':time.time(),'marker':safe_public(marker)})
            context=self.control('observe_write_context',{'scene_id':self.target['scene_id']} if self.target else {})
            for key in ('host_epoch','document_epoch','scene_id','revision'):
                if not isinstance(context.get(key),str) or not context[key]:raise FixtureBlocked('Invalid public write context')
            if self.target and any(context[key]!=self.target[key] for key in ('host_epoch','document_epoch','scene_id')):
                raise FixtureBlocked('Unexpected fixture target/document change')
            stable=stable+1 if previous==context else 1;previous=context
            if stable>=self.stable_passes:break
        else:raise FixtureBlocked('OWN fixture did not settle within pass bound')
        acquired=self.control('write_lease_acquire',{'scene_id':context['scene_id'],'expected_revision':context['revision'],'ttl_seconds':3600})
        if any(acquired.get(key)!=context[key] for key in ('host_epoch','document_epoch','scene_id','revision')):raise FixtureBlocked('Acquired fixture target changed')
        if self.owner is not None and acquired.get('principal_id')!=self.owner:raise FixtureBlocked('Fixture principal changed')
        if not isinstance(acquired.get('principal_id'),str) or not acquired.get('lease_id'):raise FixtureBlocked('Invalid public lease receipt')
        self.owner=acquired['principal_id'];self.lease=acquired;self.target=context

    def call(self,port,token,name,arguments,request_id):
        global _CURRENT_PHASE
        _CURRENT_PHASE='own-case-'+str(request_id)+'-'+name
        self.begin()
        try:return rpc(port,token,'tools/call',{'name':name,'arguments':arguments},request_id)['result']
        finally:
            original_error=sys.exc_info()[0]
            try:self.cleanup()
            except Exception:
                if original_error is None:raise


def tool_call(port, token, name, arguments, request_id):
    if _FIXTURE_PHASES is not None:return _FIXTURE_PHASES.call(port,token,name,arguments,request_id)
    return rpc(port,token,'tools/call',{'name':name,'arguments':arguments},request_id)['result']


def envelope(result):
    return result.get("structuredContent") or {}


def payload(result):
    return envelope(result).get("data") or {}


def error_code(result):
    env = envelope(result)
    errors = env.get("errors") or []
    return errors[0].get("code") if errors else env.get("code")


def resolve_pointer(document, pointer):
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        raise ValueError(f"Invalid JSON Pointer: {pointer!r}")
    current = document
    for raw in pointer[1:].split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(current, list):
            current = current[int(token)]
        elif isinstance(current, dict):
            current = current[token]
        else:
            raise KeyError(token)
    return current


def registry_errors(env, observation_schema):
    errors = []
    data = env.get("data") or {}
    cores = data.get("observations") or []
    registry = data.get("registry") or {}
    artifacts = registry.get("artifacts") or []
    transforms = registry.get("transforms") or []
    validator = Draft202012Validator(observation_schema)
    for core in cores:
        for error in validator.iter_errors(core):
            errors.append({"kind": "observation_schema", "path": list(error.path), "message": error.message})
    ids = set()
    for artifact in artifacts:
        missing = [key for key in ("artifact_id", "observation_id", "image_id", "role", "resource_pointer") if key not in artifact]
        if missing:
            errors.append({"kind": "artifact_fields", "missing": missing, "artifact": artifact})
            continue
        if artifact["artifact_id"] in ids:
            errors.append({"kind": "duplicate_artifact", "artifact_id": artifact["artifact_id"]})
        ids.add(artifact["artifact_id"])
        try:
            target = resolve_pointer(env, artifact["resource_pointer"])
        except Exception as exc:
            errors.append({"kind": "pointer", "artifact_id": artifact["artifact_id"], "error": str(exc)})
            continue
        if not isinstance(target, dict) or "uri" not in target or "sha256" not in target:
            errors.append({"kind": "pointer_target", "artifact_id": artifact["artifact_id"], "target": target})
        matching = [core for core in cores if core.get("observation_id") == artifact["observation_id"]]
        if not matching:
            errors.append({"kind": "artifact_observation", "artifact_id": artifact["artifact_id"]})
    roles = {(item.get("role"), item.get("image_id")) for item in artifacts}
    for core in cores:
        for image in core.get("images") or []:
            for role in ("source_image", "delivered_image"):
                if (role, image.get("image_id")) not in roles:
                    errors.append({"kind": "missing_image_artifact", "role": role, "image_id": image.get("image_id")})
        for index, channel in enumerate(core.get("channels") or []):
            for role, pointer in (
                ("channel_raw", f"/data/observations/{cores.index(core)}/channels/{index}/raw"),
                ("channel_preview", f"/data/observations/{cores.index(core)}/channels/{index}/preview/asset"),
            ):
                if (role, image_id_for(core)) not in roles and role not in {item.get("role") for item in artifacts}:
                    errors.append({"kind": "missing_channel_artifact", "role": role, "channel": channel.get("channel_id"), "pointer": pointer})
    for transform in transforms:
        missing = [
            key for key in (
                "transform_id", "observation_id", "image_id", "transform_pointer",
                "source_artifact_id", "delivered_artifact_id",
            ) if key not in transform
        ]
        if missing:
            errors.append({"kind": "transform_fields", "missing": missing, "transform": transform})
            continue
        try:
            target = resolve_pointer(env, transform["transform_pointer"])
        except Exception as exc:
            errors.append({"kind": "transform_pointer", "transform_id": transform["transform_id"], "error": str(exc)})
            continue
        if not isinstance(target, dict) or "source_to_delivered" not in target:
            errors.append({"kind": "transform_target", "transform_id": transform["transform_id"]})
        for key in ("source_artifact_id", "delivered_artifact_id"):
            if transform[key] not in ids:
                errors.append({"kind": "transform_binding", "transform_id": transform["transform_id"], "missing": transform[key]})
    return errors


def image_id_for(core):
    return (core.get("images") or [{}])[0].get("image_id")


def _load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module)
    return module


def portable_check(addon_root):
    spec=json.loads(SPEC.read_text(encoding="utf-8"))
    actual=_load("conformance_schemas",addon_root/"blender_ai_bridge/tools/contract_schemas.py").SCHEMAS
    expected={tool["name"]:tool["inputSchema"] for tool in spec["tools"]}
    mismatches={name:schema_diff(canonical(schema),canonical(actual.get(name,{}))) for name,schema in expected.items()}
    for schema in [*expected.values(),*actual.values(),json.loads(OBSERVATION_SCHEMA.read_text(encoding="utf-8"))]:
        Draft202012Validator.check_schema(schema)
    pointer=resolve_pointer({"a/b":{"~":[42]}},"/a~1b/~0/0") == 42
    report={"scope":"portable schemas and pointer helpers only; no live observation/image/negative-code claim",
            "contract_tools":len(expected),"mismatches":{name:value for name,value in mismatches.items() if value},"pointer_helpers":pointer}
    report['ok']=len(expected)==12 and not report['mismatches'] and pointer
    print(json.dumps(report,indent=2));return 0 if report['ok'] else 1


def main(argv=None):
    global _TRANSPORT, _FIXTURE_PHASES, _TRACE, _CURRENT_PHASE, _REPORT_FILE, _REPORT_STATE, _REPORT_IO_ERROR
    parser=argparse.ArgumentParser(description="Conformance against an explicitly owned isolated host; no automatic Blender/profile/discovery access")
    parser.add_argument("--portable-only",action="store_true")
    parser.add_argument("--addon-root",type=Path,default=PROJECT/"addon")
    parser.add_argument("--credential-file",type=Path)
    parser.add_argument("--fixture-pass-file",type=Path)
    parser.add_argument("--report-file",type=Path,help="write atomic UTF-8 public report checkpoints to a fresh caller-owned path")
    args=parser.parse_args(argv)
    if args.portable_only:return portable_check(args.addon_root)
    if args.credential_file is None:parser.error("--credential-file is required for a separately owned isolated native host")
    if args.fixture_pass_file is None:parser.error("--fixture-pass-file is required for actual owned GUI control passes")
    _REPORT_FILE=args.report_file
    _REPORT_STATE={"report_complete":False,"ok":False,"public_responses":[]}
    _REPORT_IO_ERROR=None
    if _REPORT_FILE is not None:
        _REPORT_FILE=_REPORT_FILE.absolute()
        if not _REPORT_FILE.parent.is_dir():parser.error("--report-file parent directory must already exist")
        if _REPORT_FILE.exists() or _REPORT_FILE.is_symlink():parser.error("--report-file must name a fresh path")
        try:_write_report_checkpoint()
        except Exception as exc:
            print("CONFORMANCE_REPORT_WRITE_FAILED: %s" % type(exc).__name__,file=sys.stderr)
            return 1
    credential=json.loads(args.credential_file.read_text(encoding="utf-8"))
    proxy=_load("conformance_proxy",args.addon_root/"blender_ai_bridge/mcp_server.py")
    _TRANSPORT=proxy.Stdio(credential=credential)
    instance=credential['instance_id'];port=credential['port'];token=None
    _TRACE=[];_CURRENT_PHASE='metadata'
    _FIXTURE_PHASES=FixtureLeases(FixturePassBarrier(args.fixture_pass_file,authenticated_host_identity(proxy,_TRANSPORT,credential)))
    spec = json.loads(SPEC.read_text(encoding="utf-8"))
    observation_schema = json.loads(OBSERVATION_SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(observation_schema)
    expected = {tool["name"]: tool["inputSchema"] for tool in spec["tools"]}

    report={"spec":str(SPEC),"observation_schema":str(OBSERVATION_SCHEMA),"instance":instance,
            "contract_tools":len(expected),"invalid_schemas":[],"mismatches":{},"missing":[],
            "public_responses":_TRACE,"report_complete":False,"ok":False}
    _REPORT_STATE=report
    exit_code=1
    execution_finished=False
    try:
        listed = rpc(port, token, "tools/list")["result"]["tools"]
        actual = {tool["name"]: tool.get("inputSchema") or {} for tool in listed}
        report.update({
            "tool_count": len(listed),
            "contract_tools": len(expected),
            "missing": sorted(set(expected) - set(actual)),
            "invalid_schemas": [],
            "mismatches": {},
        })
        _write_report_checkpoint()
        for name in sorted(expected):
            if name not in actual:
                continue
            for label, schema in (("expected", expected[name]), ("actual", actual[name])):
                try:
                    Draft202012Validator.check_schema(schema)
                except Exception as exc:
                    report["invalid_schemas"].append({"tool": name, "side": label, "error": str(exc)})
            differences = schema_diff(canonical(expected[name]), canonical(actual[name]))
            if differences:
                report["mismatches"][name] = differences
        report["mismatch_count"] = sum(len(items) for items in report["mismatches"].values())

        checks = {}
        codes = {}
        try:
            delivery = {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"}
            view = {
                "kind": "diagnostic",
                "projection": "perspective",
                "resolution": {"width": 320, "height": 240},
            }
            setup = (
                "import bpy\n"
                "bpy.ops.object.select_all(action='SELECT')\n"
                "bpy.ops.object.delete(use_global=False)\n"
                "bpy.ops.mesh.primitive_cube_add(size=0.5, location=(0, 0, 0.25))\n"
                "cube = bpy.context.active_object\n"
                "cube.name = 'ConformanceCube'\n"
                "bpy.ops.object.camera_add(location=(3, -3, 2.4))\n"
                "bpy.context.active_object.name = 'ConformanceCamera'\n"
                "bpy.context.scene.camera = bpy.context.active_object\n"
                "result = {'cube': cube.name}\n"
            )
            setup_result = tool_call(port, token, "execute_bpy_script", {"code": setup}, 100)
            checks["setup"] = setup_result.get("isError") is False
            if not checks['setup']:
                report['primary_setup_response']=safe_public(setup_result)
                raise FixtureBlocked('OWN setup failed; dependent cases were not called')

            caps = tool_call(port, token, "get_capabilities", {"session_id": "conformance"}, 101)
            caps_data = payload(caps)
            checks["capabilities_fields"] = all(
                key in caps_data for key in ("session", "channels", "modes", "delivery", "coordinates", "limits")
            )
            checks["capabilities_session"] = (caps_data.get("session") or {}).get("session_id") == "conformance"

            base_args = {
                "session_id": "conformance",
                "view": view,
                "channels": ["rgb"],
                "consistency": "live_revision_guarded",
                "allow_partial": True,
                "delivery": delivery,
                "scope": {"object_ids": ["ConformanceCube"]},
            }
            observed = tool_call(port, token, "observe_scene", base_args, 102)
            obs_env = envelope(observed)
            obs_data = payload(observed)
            observation_id = obs_data.get("observation_id")
            artifact_id = "artifact-%s-source" % observation_id
            checks["observe_complete"] = obs_env.get("status") in {"complete", "partial"}
            checks["observation_schema"] = bool(observation_id) and not [
                error for error in registry_errors(obs_env, observation_schema) if error["kind"] == "observation_schema"
            ]
            registry_problems = registry_errors(obs_env, observation_schema)
            checks["registry_pointers"] = bool(observation_id) and not registry_problems
            report["registry_problems"] = registry_problems[:20]
            checks["image_delivery"] = any(
                part.get("type") == "image" and part.get("data")
                for part in observed.get("content") or []
            )

            if not isinstance(observation_id,str) or not observation_id or obs_env.get('status') not in {'complete','partial'} or observed.get('isError'):
                report['primary_observation_response']=safe_public(observed)
                raise FixtureBlocked('Initial observation absent/error; dependent cases were not called')

            missing_caps = tool_call(port, token, "get_capabilities", {}, 103)
            codes["missing_session_id"] = error_code(missing_caps)

            unknown = tool_call(
                port, token, "observe_scene", {**base_args, "session_id": "missing-session"}, 104
            )
            codes["unknown_session"] = error_code(unknown)

            crop_oob = tool_call(
                port,
                token,
                "crop_observation",
                {
                    "observation_id": observation_id,
                    "source_image_artifact_id": artifact_id,
                    "rectangle": {"x": 300, "y": 200, "width": 100, "height": 100},
                    "coordinate_space": "source_pixels",
                    "resampling": "none",
                    "delivery": delivery,
                },
                105,
            )
            codes["crop_out_of_bounds"] = error_code(crop_oob)

            pick_oob = tool_call(
                port,
                token,
                "pick_surface",
                {
                    "observation": {"observation_id": observation_id, "access_mode": "live_if_unchanged"},
                    "image_artifact_id": artifact_id,
                    "pixel": {"x": 320, "y": 120, "coordinate_space": "source_pixels"},
                    "layer_policy": "first_visible",
                    "include_uv_overlap_impact": True,
                },
                106,
            )
            codes["pick_out_of_bounds"] = error_code(pick_oob)

            inspect_missing = tool_call(
                port,
                token,
                "inspect_object",
                {
                    "observation": {"observation_id": observation_id, "access_mode": "live_if_unchanged"},
                    "object_id": "DoesNotExist",
                    "fields": ["geometry"],
                    "geometry_state": "both",
                },
                107,
            )
            codes["object_not_found"] = error_code(inspect_missing)

            second = tool_call(
                port,
                token,
                "observe_scene",
                {
                    **base_args,
                    "view": {
                        "kind": "diagnostic",
                        "projection": "perspective",
                        "resolution": {"width": 256, "height": 192},
                    },
                },
                108,
            )
            second_id = payload(second).get("observation_id")
            if not isinstance(second_id,str) or not second_id or second.get('isError'):
                report['primary_secondary_observation_response']=safe_public(second)
                raise FixtureBlocked('Second observation absent/error; comparison/dependent cases were not called')
            criterion = [
                {
                    "criterion_id": "c1",
                    "statement": "The subject is visible.",
                    "required_evidence": ["observation"],
                    "requirement_source": "conformance",
                    "tolerance_spec_id": None,
                }
            ]
            incomparable = tool_call(
                port,
                token,
                "compare_observations",
                {
                    "before_observation_id": observation_id,
                    "after_observation_id": second_id,
                    "target_scope": {"object_ids": ["ConformanceCube"]},
                    "channels": ["rgb"],
                    "alignment": "same_view_required",
                    "allowed_changes": ["none"],
                    "protected_properties": [],
                    "task_criteria": criterion,
                },
                109,
            )
            codes["incomparable"] = error_code(incomparable)

            bad_artifact = tool_call(
                port,
                token,
                "analyze_reference",
                {
                    "image_artifact_id": "artifact-doesnotexist-source",
                    "analyses": ["depth"],
                    "model_ids": ["moge"],
                    "requested_use": "visual_hypothesis",
                    "delivery": delivery,
                },
                110,
            )
            codes["artifact_unavailable"] = error_code(bad_artifact)

            unavailable = tool_call(
                port,
                token,
                "analyze_reference",
                {
                    "image_artifact_id": artifact_id,
                    "analyses": ["intrinsics"],
                    "model_ids": ["moge"],
                    "requested_use": "visual_hypothesis",
                    "delivery": delivery,
                },
                111,
            )
            codes["model_unavailable"] = error_code(unavailable)

            moved = tool_call(
                port,
                token,
                "execute_bpy_script",
                {"code": "import bpy\nbpy.data.objects['ConformanceCube'].location.x += 0.1\nresult = {'moved': True}\n"},
                112,
            )
            report['fixture_move_success']=moved.get('isError') is False
            if not report['fixture_move_success']:
                report['primary_move_response']=safe_public(moved)
                raise FixtureBlocked('Intentional OWN move failed; old-observation stale case was not called')
            # The next explicit case settles/acquires a fresh S3 lease; the OLD
            # Agent Eyes observation id is deliberately preserved for stale validation.
            stale = tool_call(
                port,
                token,
                "pick_surface",
                {
                    "observation": {"observation_id": observation_id, "access_mode": "live_if_unchanged"},
                    "image_artifact_id": artifact_id,
                    "pixel": {"x": 160, "y": 120, "coordinate_space": "source_pixels"},
                    "layer_policy": "first_visible",
                    "include_uv_overlap_impact": True,
                },
                113,
            )
            codes["stale_observation"] = error_code(stale)
        except Exception as exc:
            report["live_error"] = "%s: %s" % (type(exc).__name__, exc)
            if isinstance(exc,FixtureBlocked):report["blocked_reason"]=str(exc)
            _write_report_checkpoint()

        expected_codes = {
            "missing_session_id": "INVALID_INPUT",
            "unknown_session": "SESSION_NOT_FOUND",
            "crop_out_of_bounds": "OUT_OF_BOUNDS",
            "pick_out_of_bounds": "OUT_OF_BOUNDS",
            "object_not_found": "OBJECT_NOT_FOUND",
            "incomparable": "INCOMPARABLE_OBSERVATIONS",
            "artifact_unavailable": "ARTIFACT_UNAVAILABLE",
            "model_unavailable": "MODEL_UNAVAILABLE",
            "stale_observation": "STALE_OBSERVATION",
        }
        for name in ('setup','capabilities_fields','capabilities_session','observe_complete','observation_schema','registry_pointers','image_delivery'):
            checks.setdefault(name,False)
        checks.update({("code_%s" % name): codes.get(name) == expected for name, expected in expected_codes.items()})
        report["checks"] = checks
        report["negative_codes"] = codes
        report["negative_results"] = {
            "pick_out_of_bounds": {
                "status": envelope(pick_oob).get("status") if "pick_oob" in locals() else None,
                "errors": envelope(pick_oob).get("errors") if "pick_oob" in locals() else None,
            },
            "stale_observation": {
                "status": envelope(stale).get("status") if "stale" in locals() else None,
                "errors": envelope(stale).get("errors") if "stale" in locals() else None,
                "moved": moved.get("isError") if "moved" in locals() else None,
                "moved_result": (moved.get("structuredContent") or {}).get("result") if "moved" in locals() else None,
                "moved_modified": (moved.get("structuredContent") or {}).get("objects_modified") if "moved" in locals() else None,
                "observation_revision": payload(stale).get("observation_revision") if "stale" in locals() else None,
                "current_revision": payload(stale).get("current_revision") if "stale" in locals() else None,
                "stale_flag": payload(stale).get("stale") if "stale" in locals() else None,
            },
        }
        report["failures"] = sorted(name for name, passed in checks.items() if not passed)
        if report.get("blocked_reason"):report["blocked_checks"]={name:report["blocked_reason"] for name in report["failures"]}
        report["ok"] = (
            not report["missing"]
            and not report["invalid_schemas"]
            and not report["mismatches"]
            and not report["failures"]
        )
        report['public_responses']=_TRACE
        live_names=sorted({row.get('tool') for row in _TRACE if row.get('tool') in expected})
        report['live_contract_tool_names']=live_names
        report['live_contract_tool_count']=len(live_names)
        report['live_unexercised_tool_names']=sorted(set(expected)-set(live_names))
        report['coverage_scope']='12 schema declarations; only recorded tool names were exercised live'
        if _REPORT_IO_ERROR:
            report['report_io_error']=_REPORT_IO_ERROR
            report['ok']=False
        exit_code=0 if report["ok"] else 1
        execution_finished=True
    except Exception as exc:
        report['runner_error_type']=type(exc).__name__
        report['ok']=False
        exit_code=1
    finally:
        cleanup_succeeded=True
        if _FIXTURE_PHASES is not None and _FIXTURE_PHASES.lease is not None:
            try:_FIXTURE_PHASES.cleanup()
            except Exception as exc:
                cleanup_succeeded=False
                report['fixture_cleanup_error_type']=type(exc).__name__
                report['ok']=False
                exit_code=1
        report['public_responses']=_TRACE
        report['report_complete']=bool(execution_finished and cleanup_succeeded)
        _REPORT_STATE=report
    return _emit_final_report(report,exit_code)



if __name__ == "__main__":
    sys.exit(main())
