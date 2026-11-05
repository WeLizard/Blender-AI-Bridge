# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit private GUI conformance host. Exact caller-owned parent; no normal profile."""
from pathlib import Path
import json
import importlib
import os
import sys
import tempfile
import threading
import time
import bpy
import addon_utils

_TESTS=Path(__file__).resolve().parent
sys.path.insert(0,str(_TESTS))
from shared_gpu_mcp_e2e import validate_native_run


def atomic(path, payload):
    temporary = path.with_suffix('.writing')
    temporary.write_text(json.dumps(payload, indent=2), encoding='utf-8')
    # A Windows reader can briefly deny replacement of the old marker.
    # Keep the same complete temporary file and retry only its publication.
    deadline = time.monotonic() + 1.0
    while True:
        try:
            temporary.replace(path)
            return
        except PermissionError as error:
            if os.name != 'nt' or getattr(error, 'winerror', None) != 5:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(0.005, remaining))
            if time.monotonic() >= deadline:
                raise


def write_pass_marker(path,identity,counter,stopped=False):
    """Public TEST scheduling barrier, never a lifetime/security/render-frame proof."""
    assert set(identity)=={'host_epoch','instance_id','pid'}
    assert all(isinstance(identity[key],str) and identity[key] for key in ('host_epoch','instance_id'))
    assert type(identity['pid']) is int and identity['pid']>0
    assert type(counter) is int and counter>=0 and type(stopped) is bool
    payload={**identity,'counter':counter,'stopped':stopped}
    atomic(path,payload)
    return payload


def install_unavailable_comfy(addon):
    """Trusted fixture dependency seam, outside Bridge RPC/script sandbox."""
    provider=importlib.import_module(addon.__name__+'.tools.comfy_bridge')
    assert Path(provider.__file__).resolve()==Path(addon.__file__).resolve().parent/'tools/comfy_bridge.py'
    def unavailable_connection(*_args,**_kwargs):
        raise provider.ComfyError('CONFORMANCE_EXTERNAL_COMFY_DISABLED')
    provider._connection=unavailable_connection
    return {'provider_fixture':'unavailable Comfy connection','external_connections_disabled':True}


def main():
    base, package = [Path(p).resolve() for p in sys.argv[sys.argv.index('--') + 1:][:2]]
    assert not bpy.app.background and not bpy.data.filepath
    arguments=sys.argv[sys.argv.index('--')+1:]
    assert len(arguments)==4,'Own parent anchor and identity must be explicit'
    validate_native_run(base,Path(arguments[2]),'s3-conformance-',json.loads(arguments[3]))
    private = {'BLENDER_USER_CONFIG': 'config', 'BLENDER_USER_SCRIPTS': 'scripts',
               'BLENDER_USER_DATAFILES': 'datafiles', 'BLENDER_USER_EXTENSIONS': 'extensions',
               'APPDATA': 'appdata', 'LOCALAPPDATA': 'localappdata', 'USERPROFILE': 'userprofile',
               'TEMP': 'tmp', 'TMP': 'tmp', 'TMPDIR': 'tmp'}
    for key, relative in private.items():
        assert Path(os.environ[key]).resolve() == base / relative, key
    for key in ('BLENDER_AI_BRIDGE_SHARED_GPU_ROOT', 'BLENDER_AI_BRIDGE_SLOT_ROOT',
                'BLENDER_AI_BRIDGE_CANDIDATE_ROOT', 'BLENDER_AI_BRIDGE_CREDENTIAL_FILE'):
        assert key not in os.environ, key
    for filename in ('blender_ai_bridge_gpu.json', 'blender_ai_bridge_slots.json',
                     'blender_ai_bridge_candidates.json', 'userpref.blend'):
        assert not (base / 'config' / filename).exists(), filename
    tempfile.tempdir = os.environ['TEMP']
    sys.path.insert(0, str(package.parent))
    import blender_ai_bridge as addon
    from blender_ai_bridge import server
    from blender_ai_bridge.tools import gpu_config, slots
    assert Path(addon.__file__).resolve() == package / '__init__.py'
    enabled = False
    finished = False
    pass_identity = None
    pass_counter = 0
    pass_path = base / 'fixture-pass.json'

    def finish():
        nonlocal finished
        if finished:
            return
        finished = True
        errors = []
        if enabled:
            try:
                addon_utils.disable('blender_ai_bridge', default_set=False)
            except BaseException as exc:
                errors.append(type(exc).__name__ + ': ' + str(exc))
        marker = write_pass_marker(pass_path, pass_identity, pass_counter, stopped=True) if pass_identity is not None else None
        atomic(base / 'stopped.json', {'pid': os.getpid(), 'cleanup_errors': errors,
                                      'fixture_pass_last': marker, 'fixture_pass_stopped': marker is not None and marker['stopped'],
                                      'server_stopped': server.STATE['server'] is None,
                                      'slots_manager_stopped': slots.MANAGER is None})
        if errors:
            raise RuntimeError('Owned conformance host cleanup failed')

    try:
        addon_utils.enable('blender_ai_bridge', default_set=False, persistent=False)
        enabled = True
        comfy_fixture = install_unavailable_comfy(addon)
        server.start()
        # Explicit existing per-instance transport configuration, not authority instrumentation.
        server.STATE['request_timeout'] = 600
        assert gpu_config.require() is None and not gpu_config._STATE['configured']
        assert slots.MANAGER is None and slots.INITIALIZATION_ERROR is None
        receipt = server.grant_credential(base / 'admin.credential.json', 'admin')
        assert receipt['role'] == 'admin'
        pass_identity = {'host_epoch':server.principal_auth.AUTHORITY.host_epoch,
                         'instance_id':server.STATE['instance_id'],'pid':os.getpid()}
        write_pass_marker(pass_path, pass_identity, pass_counter)  # counter 0 before READY
        atomic(base / 'ready.json', {'pid': os.getpid(), 'instance_id': server.STATE['instance_id'],
                                    'port': server.STATE['port'], 'principal': receipt,
                                    'fixture_pass_file':str(pass_path),'fixture_pass_identity':pass_identity,
                                    'shared_gpu_configured': False, 'slot_manager': False,
                                    'product_timer_registered': server._TIMER is not None and bpy.app.timers.is_registered(server._TIMER),
                                    'request_timeout': server.STATE['request_timeout'], 'comfy_provider_fixture': comfy_fixture})

        def control():
            nonlocal pass_counter
            pass_counter += 1
            write_pass_marker(pass_path, pass_identity, pass_counter)
            if not (base / 'stop').exists():
                return 0.05
            finish()
            bpy.ops.wm.quit_blender()
            return None

        # Keep the product's unchanged dispatch/maintenance timer. This second
        # callback publishes an actual main-thread callback counter and handles only
        # the exact own stop flag. It never pumps work or changes scene/bpy state.
        bpy.app.timers.register(control, first_interval=0.05, persistent=True)
        # Return to the real own GUI event loop, without activating another window.
    except BaseException:
        try:
            finish()
        except BaseException:
            pass  # Cleanup error was recorded; preserve the original startup failure.
        raise


if __name__ == '__main__':
    main()

