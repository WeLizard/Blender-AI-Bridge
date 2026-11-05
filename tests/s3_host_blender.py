# SPDX-License-Identifier: GPL-3.0-or-later
"""Disposable factory-only S3 host. File controls are trusted fixture enums, never RPC tools."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import tempfile
import threading

import bpy
import addon_utils
# Blender --python does not guarantee the script directory on sys.path.
# Anchor the trusted sibling fixture to this file, never the process cwd.
_TESTS_DIRECTORY = Path(__file__).resolve().parent
sys.path.insert(0, str(_TESTS_DIRECTORY))
from shared_gpu_host_blender import create_fixture, fixture_fingerprint
from shared_gpu_mcp_e2e import validate_native_run


def write_json(path, value):
    temporary = path.with_suffix('.writing')
    temporary.write_text(json.dumps(value, sort_keys=True), encoding='utf-8')
    temporary.replace(path)


def main():
    base, package = (Path(p).resolve() for p in sys.argv[sys.argv.index('--') + 1:][:2])
    arguments=sys.argv[sys.argv.index('--') + 1:]
    assert len(arguments)==4, 'Explicit private parent anchor is required'
    temp_root=Path(arguments[2])
    expected_parent=json.loads(arguments[3])
    validate_native_run(base.parent,temp_root,'s3-native-',expected_parent)
    assert base.name=='master' and base==base.resolve(strict=True) and not base.is_symlink() and not getattr(base,'is_junction',lambda:False)()
    assert not bpy.app.background and not bpy.data.filepath
    tempfile.tempdir = os.environ['TEMP']
    for key, relative in {'BLENDER_USER_CONFIG':'config','BLENDER_USER_SCRIPTS':'scripts',
                         'BLENDER_USER_DATAFILES':'datafiles','BLENDER_USER_EXTENSIONS':'extensions',
                         'APPDATA':'appdata','LOCALAPPDATA':'localappdata','USERPROFILE':'userprofile',
                         'TEMP':'tmp','TMP':'tmp','TMPDIR':'tmp'}.items():
        assert Path(os.environ[key]).resolve() == base / relative, key
    commands, responses = base / 'commands', base / 'responses'
    commands.mkdir(); responses.mkdir()
    cpu_commands=base/'cpu-commands';cpu_commands.mkdir()
    cpu_stop=threading.Event();cpu_thread=None;finished=False;event_counter=None;manual_events=0
    owned = []
    original_popen = subprocess.Popen
    class OwnedPopen(original_popen):
        def __init__(self, command, *args, **kwargs):
            assert isinstance(command, (list, tuple))
            if str(command[0]).casefold() == str(bpy.app.binary_path).casefold():
                assert all(flag in command for flag in ('--background','--factory-startup','--disable-autoexec'))
                assert command[command.index('--python-exit-code') + 1] == '1'
                private = Path(kwargs['cwd']).resolve()
                assert private.is_relative_to(base / 'slot-data' / 'work')
                for key in ('TEMP','TMP','BLENDER_USER_CONFIG','BLENDER_USER_SCRIPTS','BLENDER_USER_DATAFILES',
                            'BLENDER_USER_EXTENSIONS','APPDATA','LOCALAPPDATA','USERPROFILE'):
                    assert Path(kwargs['env'][key]).resolve().is_relative_to(private), key
            super().__init__(command, *args, **kwargs)
            owned.append(self)
    subprocess.Popen = OwnedPopen
    enabled = False
    def finish():
        nonlocal finished
        if finished:return
        finished=True
        failures=[]
        cpu_stop.set()
        if event_counter is not None and event_counter in bpy.app.handlers.depsgraph_update_post:
            bpy.app.handlers.depsgraph_update_post.remove(event_counter)
        if cpu_thread is not None:
            cpu_thread.join(timeout=5)
            if cpu_thread.is_alive():failures.append('trusted CPU fixture thread did not stop')
        if enabled:
            try:addon_utils.disable('blender_ai_bridge',default_set=False)
            except BaseException as exc:failures.append(type(exc).__name__+': '+str(exc))
        subprocess.Popen = original_popen
        write_json(base / 'stopped.json',{'pid':os.getpid(),'children_exited':all(p.poll() is not None for p in owned),
                   'children':[{'pid':p.pid,'exit_code':p.poll()} for p in owned],
                   'cleanup_errors':failures,'fixture_thread_stopped':cpu_thread is None or not cpu_thread.is_alive(),
                   'pump_scheduling_seam':'sole actual GUI timer calls unchanged server._timer; bounded pause suppresses dispatch only',
                   'final_fingerprint':fixture_fingerprint()})
        if failures or any(p.poll() is None for p in owned):raise RuntimeError('Owned host cleanup unconfirmed')
    try:
        create_fixture()
        bpy.context.scene.name = 'S3Primary'
        shared = bpy.data.scenes.new('S3Shared')
        shared.collection.objects.link(bpy.data.objects['S2Cube'])
        for index in range(40): bpy.data.objects['S2Cube']['bounded_%03d' % index] = index
        camera = bpy.data.objects.new('S3Camera', bpy.data.cameras.new('S3CameraData'))
        bpy.context.scene.collection.objects.link(camera)
        camera.location = (7, -8, 6)
        camera.rotation_euler = ((bpy.data.objects['S2Cube'].location - camera.location).to_track_quat('-Z','Y').to_euler())
        bpy.context.scene.camera = camera
        bpy.context.view_layer.update()
        bpy.context.preferences.edit.use_global_undo = True
        copy_path = base / 'fixture.blend'
        bpy.ops.wm.save_as_mainfile(filepath=str(copy_path), copy=True)
        write_json(base / 'initial-fingerprint.json', fixture_fingerprint())
        sys.path.insert(0, str(package.parent))
        addon_utils.enable('blender_ai_bridge', default_set=False, persistent=False); enabled = True
        from blender_ai_bridge import execution, server, write_leases, principal_auth
        from blender_ai_bridge.tools import candidate_tasks, slots
        server.start()
        # This disposable host owns one actual Blender timer pump, including
        # bounded queue-pause tests. Do not leave a second product pump active.
        if server._TIMER is not None and bpy.app.timers.is_registered(server._TIMER):
            bpy.app.timers.unregister(server._TIMER)
        def event_counter(*_args):
            nonlocal manual_events
            manual_events+=1
        bpy.app.handlers.depsgraph_update_post.append(bpy.app.handlers.persistent(event_counter))
        server.STATE['request_timeout'] = 2  # Existing transport configuration; actual calls stay owned.
        issued = {}
        for alias, role in (('writer','writer'), ('rival','writer'), ('reader','reader'), ('volatile','writer'), ('delegator','writer')):
            issued[alias] = server.grant_credential(base / (alias + '.credential.json'), role)
        write_json(base / 'ready.json', {'pid':os.getpid(),'instance_id':server.STATE['instance_id'],
                   'port':server.STATE['port'],'principals':issued,'fixture_copy_sha256':hashlib.sha256(copy_path.read_bytes()).hexdigest()})
        def cpu_control():
            # Approved native COMPONENT seam: known volatile principal only,
            # thread-safe pure CPU auth/lease locks, no bpy or Bridge HTTP.
            while not cpu_stop.wait(0.01):
                for path in tuple(cpu_commands.glob('*.json')):
                    try:
                        command=json.loads(path.read_text(encoding='utf-8'))
                        assert command=={'action':'revoke_volatile'} and path.stat().st_size<1024
                        principal_auth.AUTHORITY.revoke(issued['volatile']['principal_id'])
                        write_json(responses/path.name,{'status':'completed','action':'revoke_volatile',
                                   'source':'trusted-local pure-CPU component fixture','lease':write_leases.MANAGER.status()})
                    except BaseException as exc:
                        write_json(responses/path.name,{'status':'failed','error':type(exc).__name__+': '+str(exc)})
                    finally:path.unlink(missing_ok=True)
        cpu_thread=threading.Thread(target=cpu_control,name='s3-known-principal-fixture');cpu_thread.start()
        paused = False; tick = 0; deferred = []; timers = []
        def fingerprint():
            return hashlib.sha256(json.dumps(fixture_fingerprint(),sort_keys=True).encode()).hexdigest()
        def execute(command, identifier):
            nonlocal paused
            action = command['action']
            result = {'action':action,'tick':tick,'status':'completed','depsgraph_events_before':manual_events}
            if action == 'pause': paused = True
            elif action == 'resume': paused = False
            elif action == 'settle':
                deferred.append((tick + 30, identifier, result)); return None
            elif action == 'state':
                result.update(pending=execution.pending_count(),lease=write_leases.MANAGER.status(),
                              fingerprint=fingerprint(),filepath=bpy.data.filepath,scene=bpy.context.scene.name,
                              children=[{'pid':p.pid,'exit_code':p.poll()} for p in owned])
            elif action == 'bone_edit':
                rig=bpy.data.objects['S2Rig'];bpy.context.view_layer.objects.active=rig
                bpy.ops.object.select_all(action='DESELECT');rig.select_set(True)
                bpy.ops.object.mode_set(mode='EDIT');rig.data.edit_bones['Root'].tail.x += 0.125
                bpy.ops.object.mode_set(mode='OBJECT');bpy.context.view_layer.update()
            elif action == 'rename_scene': bpy.context.scene.name += '_Renamed'
            elif action == 'activate_shared': bpy.context.window.scene = bpy.data.scenes['S3Shared']
            elif action == 'activate_primary':
                bpy.context.window.scene = next(s for s in bpy.data.scenes if s.name.startswith('S3Primary'))
            elif action == 'delete_target':
                target=bpy.context.scene
                other=next(s for s in bpy.data.scenes if s != target)
                bpy.context.window.scene=other;bpy.data.scenes.remove(target)
            elif action == 'shared_mesh':
                bpy.data.objects['S2Cube'].data.vertices[0].co.x += 0.125;bpy.context.view_layer.update()
            elif action == 'shared_material':
                bpy.data.materials['S2Material'].node_tree.nodes.get('Principled BSDF').inputs['Roughness'].default_value=0.321
                bpy.context.view_layer.update()
            elif action == 'unsampled':
                cube=bpy.data.objects['S2Cube'];cube['zz_unsampled_s3']=cube.get('zz_unsampled_s3',0)+1
                cube.update_tag();bpy.context.view_layer.update()
            elif action in {'undo','redo'}:
                operator=getattr(bpy.ops.ed,action)
                if not operator.poll(): result.update(status='unsupported',limitation='actual bpy.ops.ed.'+action+' poll false in background context')
                else:
                    outcome=operator();result['operator_result']=sorted(outcome)
                    if 'FINISHED' not in outcome: result.update(status='unsupported',limitation='actual undo/redo did not finish')
            elif action == 'undo_fixture':
                if not bpy.ops.ed.undo_push.poll():result.update(status='unsupported',limitation='actual undo_push poll false')
                else:
                    bpy.ops.ed.undo_push(message='S3 baseline')
                    bpy.data.objects['S2Cube'].location.z += 0.125
                    bpy.context.view_layer.update();bpy.ops.ed.undo_push(message='S3 manual edit')
            elif action == 'load_copy': bpy.ops.wm.open_mainfile(filepath=str(copy_path))
            elif action == 'late_timer':
                def actual_timer():
                    cube=bpy.data.objects.get('S2Cube')
                    if cube:
                        cube['zz_late_timer_s3']=cube.get('zz_late_timer_s3',0)+1
                        cube.update_tag();bpy.context.view_layer.update()
                    write_json(responses / (identifier + '.timer.json'),{'status':'delivered','source':'actual bpy.app.timers callback'})
                    return None
                timers.append(actual_timer);bpy.app.timers.register(actual_timer,first_interval=0.1)
                result['timer_registered']=True
            elif action == 'stop_parent_control':
                assert slots.MANAGER is not None
                slots.MANAGER.authority.close()  # exact retained listener/thread only; no retirement
                result.update(control_thread_stopped=not slots.MANAGER.authority.thread.is_alive())
            elif action in {'revoke_delegator','revoke_writer'}:
                alias=action.removeprefix('revoke_');result.update(server.revoke_credential(issued[alias]['principal_id']))
            else: raise ValueError('Unknown bounded fixture action')
            result['fingerprint']=fingerprint()
            result['depsgraph_events_after']=manual_events
            return result
        def pump():
            nonlocal tick
            if (base / 'stop').exists():
                finish()
                bpy.ops.wm.quit_blender()
                return None
            try:
                tick += 1
                for path in sorted(commands.glob('*.json')):
                    identifier=path.stem
                    try:
                        command=json.loads(path.read_text(encoding='utf-8'))
                        assert set(command)=={'action'} and path.stat().st_size<1024
                        result=execute(command,identifier)
                        if result is not None:write_json(responses / path.name,result)
                    except BaseException as exc:
                        write_json(responses / path.name,{'status':'failed','error':type(exc).__name__+': '+str(exc)})
                    finally:path.unlink(missing_ok=True)
                for due, identifier, result in deferred[:]:
                    if due <= tick:
                        write_json(responses / (identifier+'.json'),{**result,'finished_tick':tick,'fingerprint':fingerprint()})
                        deferred.remove((due,identifier,result))
                # A load must not introduce a second product pump alongside this wrapper.
                if server._TIMER is not None and bpy.app.timers.is_registered(server._TIMER):
                    bpy.app.timers.unregister(server._TIMER)
                if not paused:server._timer()
                candidate_tasks.tick()
                return 0.01
            except BaseException as exc:
                write_json(base / 'fatal.json', {'error':type(exc).__name__+': '+str(exc)})
                finish()
                bpy.ops.wm.quit_blender()
                return None
        timers.append(pump)
        bpy.app.timers.register(pump, first_interval=0.05, persistent=True)
        # Return to Blender's REAL GUI event loop. No Python busy loop or fake handler calls.
    except BaseException:
        finish()
        raise


if __name__ == '__main__':main()
