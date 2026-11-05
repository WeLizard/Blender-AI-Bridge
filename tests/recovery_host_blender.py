# SPDX-License-Identifier: GPL-3.0-or-later
"""Own disposable D recovery GUI host; component controls never expose recovery RPC bypasses."""
from __future__ import annotations
import hashlib
import copy
import stat
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tempfile
import uuid

_TESTS=Path(__file__).resolve().parent
sys.path.insert(0,str(_TESTS))
import bpy
import addon_utils
from shared_gpu_host_blender import fixture_fingerprint
from recovery_mcp_e2e import atomic_json, file_tree, FootprintError
from shared_gpu_mcp_e2e import validate_native_run


def fixture_failure(exception):
    result={'status':'failed','error_type':type(exception).__name__}
    if isinstance(exception,FootprintError):result['diagnostic']=exception.diagnostic
    return result


def pin_child_close(manager, scheduler, slot_id, instance_id, original_processes):
    """Pin existing own READY handles; public PID only corroborates, never adopts."""
    with manager.lock:
        record=manager.db.read(slot_id)
        owned=manager.active.get(slot_id)
        assert owned is not None and record['state']=='ready' and owned['phase']=='running'
        process,reader=owned['process'],owned['reader'];authority=manager.authority
        assert any(process is item for item in original_processes) and process.poll() is None
        assert reader is not None and reader.is_alive() and record['pid']==process.pid
        assert record['instance_id']==instance_id and record['slot_id']==slot_id
        binding=copy.deepcopy(record['recovery_binding']);owner=copy.deepcopy(binding['owner_identity'])
        assert authority.shared is scheduler and authority.shared_owners.get(slot_id)==owner
        assert owned.get('gpu_identity')==owner and not any(job['slot_id']==slot_id for job in manager.jobs())
        epoch=authority.epoch
    assert binding['scheduler_epoch']==scheduler.epoch
    key=scheduler.owner_key(owner);path=scheduler.root/'lifetimes'/(key+'.lock');info=path.lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_size==1 and not path.is_symlink() and not getattr(path,'is_junction',lambda:False)()
    assert [info.st_dev,info.st_ino]==binding['lifetime_identity']
    return {'slot_id':slot_id,'instance_id':instance_id,'pid':process.pid,'owned':owned,'process':process,'reader':reader,
            'authority':authority,'authority_epoch':epoch,'scheduler':scheduler,'binding':binding,'owner':owner,'owner_key':key,'lifetime_path':path}


def poll_child_close(manager, scheduler, pin):
    """Observe production close/retirement only. Never call service/recover/retire."""
    process,reader=pin['process'],pin['reader'];checks={}
    checks['original_process_exited']=process.poll() is not None
    if not checks['original_process_exited']:return {'ready':False,'checks':checks}
    code=process.wait(timeout=0);reader.join(timeout=0)
    checks['original_reader_stopped']=not reader.is_alive()
    if not checks['original_reader_stopped']:return {'ready':False,'checks':checks}
    with manager.lock:record=manager.db.read(pin['slot_id'])
    checks['same_slot_binding']=(record.get('slot_id')==pin['slot_id'] and record.get('instance_id')==pin['instance_id']
        and record.get('pid')==process.pid==pin['pid'] and record.get('recovery_binding')==pin['binding'])
    checks['slot_closed']=record.get('state')=='closed' and record.get('exit_code')==code
    with manager.lock:
        authority=manager.authority
        checks['same_retained_handles']=(pin['owned'].get('process') is process and pin['owned'].get('reader') is reader)
        checks['manager_active_absent']=pin['slot_id'] not in manager.active
        checks['same_authority']=(authority is pin['authority'] and authority.epoch==pin['authority_epoch'] and authority.shared is scheduler is pin['scheduler'])
        checks['authority_retired']=(pin['slot_id'] in authority.retired and pin['slot_id'] not in authority.shared_owners
            and not any(item.get('owner')==pin['slot_id'] for item in authority.queue)
            and (authority.lease is None or authority.lease.get('owner')!=pin['slot_id']))
    if not all(checks.values()):return {'ready':False,'checks':checks}
    info=pin['lifetime_path'].lstat()
    checks['same_lifetime_identity']=(stat.S_ISREG(info.st_mode) and info.st_size==1 and not pin['lifetime_path'].is_symlink()
        and not getattr(pin['lifetime_path'],'is_junction',lambda:False)() and [info.st_dev,info.st_ino]==pin['binding']['lifetime_identity'])
    # This exact own child has no jobs. Require its real signed retirement and
    # committed removal; do not generalize raw-owner absence to recovery policy.
    with scheduler._lock():
        receipt=scheduler._receipt('owner-'+pin['owner_key']);raw=scheduler._read()
    checks['authenticated_retirement_identity']=(isinstance(receipt,dict) and receipt.get('state')=='retired' and receipt.get('identity')==pin['owner'])
    checks['own_nojob_owner_removed']=pin['owner_key'] not in raw['owners']
    return {'ready':all(checks.values()),'checks':checks,'slot_id':pin['slot_id'],'instance_id':pin['instance_id'],
            'pid':process.pid,'exit_code':code,'owner_identity':pin['owner'],'lifetime_identity':pin['binding']['lifetime_identity'],
            'evidence':'original retained wait+joined reader and actual production signed retirement; metadata alone is not exit evidence'}


class CpuOwner:
    def __init__(self,python,package,root,directory,tracked_readers,temp_root,parent_identity):
        directory.mkdir(parents=True,exist_ok=False);self.directory=directory;self.ticket=None;self.events=queue.Queue()
        env=dict(os.environ,TEMP=str(directory),TMP=str(directory),TMPDIR=str(directory),PYTHONUTF8='1',PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1')
        command=[python,str(_TESTS/'recovery_mcp_e2e.py'),'--cpu-worker',str(package),str(root),str(directory),str(temp_root),json.dumps(parent_identity)]
        self.process=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                      text=True,encoding='utf-8',env=env,cwd=directory,creationflags=0x08000000 if os.name=='nt' else 0)
        self.errors=[]
        def read(pipe,events):
            try:
                for line in pipe:
                    if events:self.events.put(json.loads(line))
                    else:self.errors.append({'stderr_line_sha256':hashlib.sha256(line.encode()).hexdigest()})
            except BaseException as exc:self.events.put({'event':'reader_error','error_type':type(exc).__name__})
            finally:pipe.close();self.events.put(None) if events else None
        self.reader=threading.Thread(target=read,args=(self.process.stdout,True),name='recovery-cpu-stdout')
        self.err_reader=threading.Thread(target=read,args=(self.process.stderr,False),name='recovery-cpu-stderr')
        tracked_readers.extend((self.reader,self.err_reader))
        try:
            self.reader.start();self.err_reader.start()
            self.ready=self.events.get(timeout=20);assert self.ready and self.ready['event']=='ready',self.ready
            assert self.ready['pid']==self.process.pid
        except BaseException:
            try:self.close()
            except BaseException:pass
            raise
    def exchange(self,action):
        self.process.stdin.write(json.dumps({'action':action})+'\n');self.process.stdin.flush()
        event=self.events.get(timeout=20);assert event and event.get('event') in {'running','finished'},event
        self.ticket=event.pop('ticket')  # actual capability retained privately, never in report/file-control response
        return event
    def close(self,abrupt=False):
        if self.process.poll() is None:
            if abrupt:self.process.terminate()  # exact retained own Popen, no PID lookup/adoption
            else:
                try:self.process.stdin.write('{"action":"exit"}\n');self.process.stdin.flush()
                except (OSError,BrokenPipeError):pass
        try:self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:self.process.kill();self.process.wait(timeout=5)
        for reader in (self.reader,self.err_reader):
            if reader.ident is not None:reader.join(timeout=5)
        for pipe in (self.process.stdin,self.process.stdout,self.process.stderr):
            if pipe is not None and not pipe.closed:pipe.close()
        assert not self.reader.is_alive() and not self.err_reader.is_alive()
        return {'pid':self.process.pid,'exit_code':self.process.returncode,'confirmed_exit':self.process.poll() is not None,
                'stdout_eof_joined':not self.reader.is_alive(),'stderr_eof_joined':not self.err_reader.is_alive()}


def main():
    base,package=map(lambda value:Path(value).resolve(),sys.argv[sys.argv.index('--')+1:][:2])
    python=sys.argv[sys.argv.index('--')+3]
    assert not bpy.app.background and not bpy.data.filepath
    arguments=sys.argv[sys.argv.index('--')+1:]
    assert len(arguments)==5, 'Explicit private parent anchor is required'
    temp_root=Path(arguments[3])
    parent_identity=json.loads(arguments[4])
    parent_identity=validate_native_run(base.parent,temp_root,'recovery-native-',parent_identity)
    assert base.name=='master' and base==base.resolve(strict=True) and not base.is_symlink() and not getattr(base,'is_junction',lambda:False)()
    private={'BLENDER_USER_CONFIG':'config','BLENDER_USER_SCRIPTS':'scripts','BLENDER_USER_DATAFILES':'datafiles',
             'BLENDER_USER_EXTENSIONS':'extensions','APPDATA':'appdata','LOCALAPPDATA':'localappdata','USERPROFILE':'userprofile',
             'TEMP':'tmp','TMP':'tmp','TMPDIR':'tmp'}
    for key,name in private.items():assert Path(os.environ[key]).resolve()==base/name,key
    tempfile.tempdir=os.environ['TEMP']
    commands=base/'commands';responses=base/'responses';commands.mkdir();responses.mkdir()
    workers={};child_close_pins={};all_processes=[];cpu_readers=[];enabled=False;finished=False;original_popen=subprocess.Popen
    class RetainedPopen(original_popen):
        def __init__(self,command,*args,**kwargs):
            assert isinstance(command,(list,tuple))
            if str(command[0]).casefold()==str(bpy.app.binary_path).casefold():
                assert all(flag in command for flag in ('--background','--factory-startup','--disable-autoexec'))
                assert command[command.index('--python-exit-code')+1]=='1'
                child=Path(kwargs['cwd']).resolve();assert child.is_relative_to(base/'slot-data/work')
                for key in private:assert Path(kwargs['env'][key]).resolve().is_relative_to(child),key
            super().__init__(command,*args,**kwargs);all_processes.append(self)
    subprocess.Popen=RetainedPopen
    sys.path.insert(0,str(package.parent))
    import blender_ai_bridge as addon
    from blender_ai_bridge import server
    from blender_ai_bridge.tools import gpu_config, render_jobs, slots
    assert Path(addon.__file__).resolve()==package/'__init__.py'
    def scene_digest():return hashlib.sha256(json.dumps(fixture_fingerprint(),sort_keys=True).encode()).hexdigest()
    def footprint():
        paths={'candidate':Path(os.environ['BLENDER_AI_BRIDGE_CANDIDATE_ROOT']),
               'slot':Path(os.environ['BLENDER_AI_BRIDGE_SLOT_ROOT']),
               'gpu':Path(os.environ['BLENDER_AI_BRIDGE_SHARED_GPU_ROOT']),
               'legacy':Path(render_jobs.JOB_ROOT),'config':base/'config','operations':base/'operations','cpu_artifacts':base/'cpu-workers'}
        assert all(path.resolve().is_relative_to(base.parent) for path in paths.values())
        return {name:file_tree(path,name) for name,path in paths.items()}
    def finish():
        nonlocal finished
        if finished:return
        finished=True;errors=[];worker_cleanup=[]
        for name,worker in workers.items():
            try:worker_cleanup.append({'name':name,**worker.close()})
            except BaseException as exc:errors.append({'resource':'cpu:'+name,'error_type':type(exc).__name__})
        readers=[owned['reader'] for owned in slots.MANAGER.active.values()] if slots.MANAGER else []
        if enabled:
            try:addon_utils.disable('blender_ai_bridge',default_set=False)
            except BaseException as exc:errors.append({'resource':'addon disable','error_type':type(exc).__name__})
        for process in all_processes:
            try:
                if process.poll() is None:
                    process.terminate()
                    try:process.wait(timeout=10)
                    except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
            except BaseException as exc:errors.append({'resource':'retained fallback process','error_type':type(exc).__name__})
        for reader in cpu_readers:
            try:
                if reader.ident is not None:reader.join(timeout=5)
            except BaseException as exc:errors.append({'resource':'retained fallback drainer','error_type':type(exc).__name__})
        for process in all_processes:
            for pipe in (process.stdin,process.stdout,process.stderr):
                try:
                    if pipe is not None and not pipe.closed:pipe.close()
                except BaseException as exc:errors.append({'resource':'retained fallback pipe','error_type':type(exc).__name__})
        subprocess.Popen=original_popen
        atomic_json(base/'stopped.json',{'pid':os.getpid(),'cleanup_errors':errors,'cpu_workers':worker_cleanup,
                    'all_owned_exited':all(process.poll() is not None for process in all_processes),
                    'all_readers_stopped':all(not reader.is_alive() for reader in readers) and all(not reader.is_alive() for reader in cpu_readers),
                    'processes':[{'pid':process.pid,'exit_code':process.poll()} for process in all_processes],
                    'final_scene_digest':scene_digest()})
        if errors:raise RuntimeError('Own D host cleanup uncertainty')
    try:
        bpy.ops.object.select_all(action='SELECT');bpy.ops.object.delete(use_global=False)
        bpy.ops.mesh.primitive_cube_add();bpy.context.object.name='RecoveryCube';bpy.context.view_layer.update()
        addon_utils.enable('blender_ai_bridge',default_set=False,persistent=False);enabled=True;server.start()
        shared=gpu_config.require();assert shared and not shared['error']
        principals={alias:server.grant_credential(base/(alias+'.credential.json'),role) for alias,role in (('admin','admin'),('writer','writer'),('reader','reader'))}
        initial_scene=scene_digest()
        atomic_json(base/'ready.json',{'pid':os.getpid(),'instance_id':server.STATE['instance_id'],'port':server.STATE['port'],
                   'principals':principals,'scene_digest':initial_scene,'scope':'actual MCP plus actual own CPU worker lifetime; no GPU rendering'})
        def execute(command):
            action=command['action'];name=command.get('worker')
            result={'status':'completed','action':action}
            if action=='footprint':result['footprint']=footprint()
            elif action=='pin_child_close':
                slot_id=command['slot_id'];assert slot_id not in child_close_pins and len(child_close_pins)<4
                pin=pin_child_close(slots.MANAGER,shared['scheduler'],slot_id,command['instance_id'],all_processes)
                child_close_pins[slot_id]=pin
                result['pin']={key:pin[key] for key in ('slot_id','instance_id','pid','owner_key')}
            elif action=='poll_child_close':
                result['barrier']=poll_child_close(slots.MANAGER,shared['scheduler'],child_close_pins[command['slot_id']])
            elif action=='spawn_owner':
                assert name in {'terminal','orphan'} and name not in workers
                directory=base/'cpu-workers'/name;workers[name]=CpuOwner(python,package,shared['scheduler'].root,directory,cpu_readers,temp_root,parent_identity)
                result['worker']=workers[name].ready
            elif action in {'finish_task','hold_task'}:
                assert name in workers;result['task']=workers[name].exchange(action)
            elif action=='stop_worker':
                assert name in workers;result['exit']=workers[name].close(abrupt=bool(command.get('abrupt',False)))
                path=shared['scheduler'].root/'lifetimes'/(workers[name].ready['owner_key']+'.lock')
                stat=path.stat();result['same_file_identity']=[stat.st_dev,stat.st_ino]
            elif action=='add_dependency':
                worker=workers[name];worker.process.wait(timeout=0);assert not worker.reader.is_alive()
                ticket=shared['scheduler'].enqueue(worker.ready['identity'],uuid.uuid4().hex,nonce=uuid.uuid4().hex)
                result['task_key']=shared['scheduler'].task_key({key:ticket[key] for key in ('scheduler_epoch','family_epoch','worker_epoch','task_id','reservation_nonce')})
                result['seam']='actual enqueue for own exited/not-retired owner; dependency CAS component test, not dead-worker execution'
            elif action=='post_resolution_admission':
                worker=workers[name]
                try:shared['scheduler'].enqueue(worker.ready['identity'],uuid.uuid4().hex,nonce=uuid.uuid4().hex)
                except ValueError as exc:
                    assert str(exc).startswith('GPU_OWNER_RETIRED');result['enqueue_refused']='GPU_OWNER_RETIRED'
                else:raise AssertionError('Resolved owner accepted new work')
                if worker.ticket is not None:
                    denied=shared['scheduler'].activate(worker.ticket);assert not denied['entered'];result['old_ticket_activation']=denied
            elif action=='projection':
                with shared['scheduler']._lock():
                    raw=shared['scheduler']._read();projection=shared['scheduler']._effective(raw)
                result.update(cpu_processes={name:{'pid':worker.process.pid,'alive':worker.process.poll() is None,'exit_code':worker.process.poll()} for name,worker in workers.items()},
                              raw_owners=sorted(raw['owners']),raw_records={key:value['state'] for key,value in raw['records'].items()},
                              resolved_owners=sorted(projection['owners']),resolved_tasks=sorted(projection['tasks']))
            elif action=='unsupported_legacy':
                identifier=uuid.uuid4().hex[:16]
                job_root=Path(render_jobs.JOB_ROOT).resolve()
                assert job_root.is_relative_to(base.resolve())
                job_dir=job_root/identifier
                assert job_dir.parent==job_root
                job_dir.mkdir(parents=True,exist_ok=False)
                old_record={'job_id':identifier,'status':'running_unattached'}
                with (job_dir/'job.json').open('x',encoding='utf-8',newline='\n') as handle:
                    json.dump(old_record,handle,ensure_ascii=False,indent=2)
                    handle.write('\n')
                result.update(record_id=identifier,scope='unsigned old record fixture, not completion proof')
            elif action=='scene':result['scene_digest']=scene_digest()
            else:raise ValueError('Unknown bounded recovery fixture control')
            return result
        def control():
            if (base/'stop').exists():
                finish();bpy.ops.wm.quit_blender();return None
            for path in sorted(commands.glob('*.json')):
                try:
                    assert path.stat().st_size<2048
                    command=json.loads(path.read_text(encoding='utf-8'));result=execute(command)
                except BaseException as exc:
                    result=fixture_failure(exc)
                atomic_json(responses/path.name,result);path.unlink(missing_ok=True)
            return 0.02
        bpy.app.timers.register(control,first_interval=0.02,persistent=True)
        # Product server._timer is left unchanged; return to actual own GUI event loop.
    except BaseException:
        try:finish()
        except BaseException:pass
        raise


if __name__=='__main__':main()
