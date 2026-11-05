# SPDX-License-Identifier: GPL-3.0-or-later
"""D recovery native acceptance AUTHOR harness; no process/native start during --selfcheck.

Native requires separate root grant and frozen .88 ZIP/version/SHA. Positive native
coverage is explicit gpu_task/gpu_owner OS-lifetime component integration, not GPU
rendering or all-seven-adapter qualification. Existing CPU tests own other chains.
"""
from __future__ import annotations
import argparse
import copy
import hashlib
import importlib
import json
import os
from pathlib import Path
import queue
import re
import stat as stat_module
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from unittest.mock import Mock, patch

_TESTS=Path(__file__).resolve().parent
sys.path.insert(0,str(_TESTS))
import shared_gpu_mcp_e2e as common
from s3_mcp_e2e import Audit, Http, Mcp, unpack, expect_error

ROOT=_TESTS.parent
ARTIFACTS=ROOT/'.studio-cache/recovery-20261105/native'
GUI_FLAGS=['--factory-startup','--disable-autoexec','--python-exit-code','1']
KINDS=('candidate','slot','slot_job','legacy_render','gpu_task','gpu_owner','gpu_prior')
IDENTITY_FIELDS=('scheduler_epoch','family_epoch','worker_epoch','task_id','reservation_nonce')


def atomic_json(path,value):
    temporary=path.with_suffix('.writing');temporary.write_text(json.dumps(value,indent=2),encoding='utf-8');temporary.replace(path)


class FootprintError(RuntimeError):
    """Safe fixture IO diagnostic: no exception text, absolute path or file content."""
    def __init__(self, operation, root_alias, relative, exception):
        self.diagnostic = {'operation':operation, 'root_alias':root_alias, 'relative_path':relative,
                           'exception_type':type(exception).__name__, 'errno':getattr(exception,'errno',None),
                           'winerror':getattr(exception,'winerror',None)}
        super().__init__('FOOTPRINT_IO ' + json.dumps(self.diagnostic,sort_keys=True))


def known_control_lock(root_alias, relative):
    return ((root_alias=='slot' and relative=='.coordinator-lock') or
            (root_alias=='gpu' and (relative=='.transaction/.coordinator-lock' or
             re.fullmatch(r'lifetimes/[0-9a-f]{64}\.lock',relative) is not None)))


def file_tree(root, root_alias='other'):
    """Live projection: full bytes except exact protocol locks, whose metadata is pinned.

    Known control locks have NO live byte-hash observation. Their unchanged metadata
    is not exit/completion evidence; every other ordinary file is fully hashed.
    """
    assert root_alias in {'candidate','slot','gpu','legacy','config','operations','cpu_artifacts','other'}
    root=Path(root)
    def checked(operation, relative, function):
        try:return function()
        except OSError as exc:raise FootprintError(operation,root_alias,relative,exc) from None
    def metadata(stat):
        return {'identity':[stat.st_dev,stat.st_ino], 'size_bytes':stat.st_size, 'mtime_ns':stat.st_mtime_ns}
    def ordinary(path, relative):
        stat=checked('stat',relative,path.lstat)
        if stat_module.S_ISLNK(stat.st_mode) or checked('junction_check',relative,lambda:getattr(path,'is_junction',lambda:False)()):
            raise FootprintError('ordinary_nonlink_check',root_alias,relative,ValueError())
        return stat
    if not checked('exists','.',root.exists):return {'exists':False,'entries':{}}
    root_stat=ordinary(root,'.')
    if not stat_module.S_ISDIR(root_stat.st_mode):
        raise FootprintError('root_directory_check',root_alias,'.',ValueError())
    def walk(directory):
        relative=directory.relative_to(root).as_posix()
        for child in checked('enumerate',relative,lambda:sorted(directory.iterdir())):
            child_stat=ordinary(child,child.relative_to(root).as_posix())
            yield child
            if stat_module.S_ISDIR(child_stat.st_mode):yield from walk(child)
    entries={};pinned=[]
    paths=list(walk(root))
    for path in paths:
        relative=path.relative_to(root).as_posix();stat=ordinary(path,relative)
        item={'identity':[stat.st_dev,stat.st_ino], 'kind':'directory' if stat_module.S_ISDIR(stat.st_mode) else 'file'}
        if known_control_lock(root_alias,relative):
            if not stat_module.S_ISREG(stat.st_mode) or stat.st_size!=1:
                raise FootprintError('protocol_lock_shape',root_alias,relative,ValueError())
            before=metadata(stat)
            item.update(size_bytes=1,mtime_ns=stat.st_mtime_ns,byte_hash_observed=False,
                        reason='protocol-held-lock',metadata_before=before)
            pinned.append((path,relative,before,item))
        elif stat_module.S_ISREG(stat.st_mode):
            blob=checked('byte_hash',relative,path.read_bytes)
            item.update(size_bytes=stat.st_size,sha256=hashlib.sha256(blob).hexdigest())
        elif not stat_module.S_ISDIR(stat.st_mode):
            raise FootprintError('ordinary_file_check',root_alias,relative,ValueError())
        entries[relative]=item
    for path,relative,before,item in pinned:
        after_stat=ordinary(path,relative);after=metadata(after_stat)
        if not stat_module.S_ISREG(after_stat.st_mode) or after!=before:
            raise FootprintError('protocol_lock_metadata_changed',root_alias,relative,ValueError())
        item['metadata_after']=after
    return {'exists':True,'entries':entries}


def require_retained_delta(before,after,*,overlay_allowed=False):
    assert before['exists']==after['exists'],'Recovery unexpectedly created/removed a target root'
    for name,value in before['entries'].items():assert after['entries'].get(name)==value,('Original entry changed',name)
    added=sorted(set(after['entries'])-set(before['entries']))
    if overlay_allowed:assert all(name=='.recovery' or name.startswith('.recovery/') for name in added),added
    else:assert not added,added
    return added


def require_receipt(receipt,kind,record_id,key,verify):
    payload=verify(receipt,key)
    assert payload['domain']=='bridge-recovery-resolution-v1' and payload['state']=='resolved_retained',payload
    assert payload['snapshot']['kind']==kind and payload['snapshot']['record_id']==record_id,payload
    assert payload['preview_digest'] and len(payload['preview_digest'])==64
    return {'kind':kind,'record_id':record_id,'state':payload['state'],
            'receipt_sha256':hashlib.sha256(json.dumps(receipt,sort_keys=True,separators=(',',':')).encode()).hexdigest()}


def cpu_worker(package,root,work,temp_root,expected_parent):
    """Actual separate CPU process arms its OWN immutable lifetime; no fake proof/GPU work."""
    package,root,work=map(lambda value:Path(value).resolve(),(package,root,work))
    container=root.parent
    common.validate_native_run(container,Path(temp_root),'recovery-native-',json.loads(expected_parent))
    assert root.name=='shared-gpu' and work.is_relative_to(container)
    assert Path(os.environ['TEMP']).resolve().is_relative_to(container)
    sg,gw=common.portable_modules(package)
    scheduler=sg.Scheduler.open_existing(root);owner=gw.LifetimeOwner(scheduler,uuid.uuid4().hex)
    def send(value):print(json.dumps(value),flush=True)
    send({'event':'ready','pid':os.getpid(),'identity':owner.identity,'owner_key':scheduler.owner_key(owner.identity),
          'lifetime_identity':owner.lifetime_identity,'evidence':'actual CPU worker lifetime; no GPU execution'})
    for line in sys.stdin:
        command=json.loads(line);action=command['action']
        if action=='exit':return 0
        assert action in {'finish_task','hold_task'}
        ticket=scheduler.enqueue(owner.identity,uuid.uuid4().hex,nonce=uuid.uuid4().hex)
        assert scheduler.offer(ticket)['offered'],'Actual FIFO offer unavailable; fixture must not bypass admission'
        task_identity={key:ticket[key] for key in IDENTITY_FIELDS};task_key=scheduler.task_key(task_identity)
        with owner.execution(ticket):
            if action=='hold_task':
                send({'event':'running','task_key':task_key,'identity':task_identity,'ticket':ticket})
                control=json.loads(sys.stdin.readline())
                if control['action']=='exit_abrupt':os._exit(9)  # exact own process; no fake terminal receipt
                assert control['action']=='finish'
            (work/'cpu-body-entered.txt').write_text('actual synchronous CPU fixture body',encoding='utf-8')
        send({'event':'finished','task_key':task_key,'identity':task_identity,'ticket':ticket})
    return 0


class Fixture:
    def __init__(self,base):self.base=base;self.counter=0
    def action(self,action,**parameters):
        self.counter+=1;identifier='%06d'%self.counter
        atomic_json(self.base/'commands'/(identifier+'.json'),{'action':action,**parameters})
        target=self.base/'responses'/(identifier+'.json')
        common.wait_for(target.exists,timeout=25,label='owned recovery fixture '+action)
        value=json.loads(target.read_text(encoding='utf-8'));assert value.get('status')=='completed',value
        return value
    def footprint(self):return self.action('footprint')['footprint']


class Run:
    def __init__(self,artifact,work,package,audit):
        self.artifact=artifact;self.work=work;self.package=package;self.audit=audit;self.report=audit.report
        self.host=None;self.log=None;self.proxies=[];self.queue_fixture=None;self.fixture=None
    def launch(self,args):
        parent_identity=common.native_parent_identity(args.temp_root)
        self.work.mkdir(exist_ok=False);common.validate_native_run(self.work,args.temp_root,'recovery-native-',parent_identity)
        self.base=self.work/'master';self.base.mkdir()
        self.queue_fixture=common.QueueFixture()
        self.env=common.make_env(self.base,self.work/'shared-gpu',self.work/'discovery','http://127.0.0.1:'+str(self.queue_fixture.server_address[1]))
        # Deliberately absent own storage before preview. No product has opened it.
        for name in ('candidate-data','slot-data'):
            path=(self.base/name).resolve();assert path.parent==self.base.resolve();path.rmdir()
        assert 'BLENDER_AI_BRIDGE_CREDENTIAL_FILE' not in self.env
        if os.name!='nt':raise RuntimeError('Reviewed minimized GUI startup is Windows-only')
        startup=subprocess.STARTUPINFO();startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW;startup.wShowWindow=7
        command=[str(args.blender.resolve()),*GUI_FLAGS,'--python',str(_TESTS/'recovery_host_blender.py'),'--',str(self.base),str(self.package),args.python,str(args.temp_root),json.dumps(parent_identity)]
        self.log=(self.artifact/'master.log').open('w',encoding='utf-8')
        self.host=subprocess.Popen(command,cwd=self.base,env=self.env,stdout=self.log,stderr=subprocess.STDOUT,startupinfo=startup,creationflags=0x00000008)
        self.report.update(host_pid=self.host.pid,host_command=command);self.audit.save()
        ready=self.base/'ready.json'
        def is_ready():
            assert self.host.poll() is None,'Own recovery host exited before READY'
            return ready.exists()
        common.wait_for(is_ready,timeout=90,label='own recovery GUI READY')
        self.ready=json.loads(ready.read_text(encoding='utf-8'));self.report['host']=self.ready;self.fixture=Fixture(self.base)
        self.drivers={};self.sessions={}
        for alias in ('admin','writer','reader'):
            path=self.base/(alias+'.credential.json');credential=json.loads(path.read_text(encoding='utf-8'))
            driver=Http(credential,'recovery-'+alias+'-http',self.audit);self.drivers[alias]=driver
            env=dict(self.env);env['BLENDER_AI_BRIDGE_CREDENTIAL_FILE']=str(path)
            proxy=Mcp(self.package,args.python,self.ready['instance_id'],env,'recovery-'+alias+'-stdio',self.audit)
            self.proxies.append(proxy);self.sessions[alias]=proxy
        assert all(name in self.sessions['admin'].tools for name in ('recovery_preview','recovery_apply'))
        self.audit.save()
    def scenario(self,name,function):
        row={'name':name,'status':'running'};self.report['scenarios'].append(row);self.audit.save()
        try:row['evidence']=function();row['status']='passed'
        except BaseException as exc:
            row.update(status='failed',error_type=type(exc).__name__,error=str(exc))
            if isinstance(exc,(KeyboardInterrupt,SystemExit)):raise
        finally:self.audit.save()
    def cleanup(self):
        def attempt(label,function):
            try:return function()
            except BaseException as exc:
                self.report['status']='failed';self.report['cleanup_errors'].append({'resource':label,'error_type':type(exc).__name__})
        try:
            for proxy in reversed(self.proxies):
                value=attempt('proxy:'+proxy.agent,proxy.close);self.report['cleanup'].append({'proxy':proxy.agent,**(value or {})})
            if self.host is not None:
                attempt('own stop marker',lambda:(self.base/'stop').touch())
                def stop_host():
                    try:self.host.wait(timeout=60)
                    except subprocess.TimeoutExpired:
                        self.host.terminate()
                        try:self.host.wait(timeout=15)
                        except subprocess.TimeoutExpired:self.host.kill();self.host.wait(timeout=10)
                    self.report['cleanup'].append({'host_pid':self.host.pid,'exit_code':self.host.returncode,'confirmed_exit':self.host.poll() is not None})
                attempt('retained host Popen',stop_host)
            if self.log is not None:attempt('host log',self.log.close)
        finally:
            try:
                if self.queue_fixture is not None:
                    attempt('own GET fixture',self.queue_fixture.close)
                    self.report['queue_fixture']={'get_paths':self.queue_fixture.paths,'post_attempts':self.queue_fixture.post_attempts,'thread_stopped':not self.queue_fixture.thread.is_alive()}
            finally:
                def validate():
                    self.report['package_unchanged']=common.manifest(self.package)==self.report['package_before']
                    stopped=self.base/'stopped.json' if hasattr(self,'base') else None
                    if stopped is not None and stopped.exists():self.report['host_stopped']=json.loads(stopped.read_text(encoding='utf-8'))
                    if self.report['status']=='passed':
                        assert self.report['package_unchanged'] and not self.report['cleanup_errors']
                        assert self.report['host_stopped']['all_owned_exited'] and self.report['host_stopped']['all_readers_stopped']
                        assert not self.report['host_stopped']['cleanup_errors']
                        assert all(value.get('confirmed_exit') and (not value.get('proxy') or value.get('reader_stopped')) for value in self.report['cleanup'])
                        assert self.queue_fixture is not None and not self.queue_fixture.post_attempts and not self.queue_fixture.thread.is_alive()
                    self.audit.check_public(self.report,'D final report')
                attempt('final validation',validate);attempt('final report persistence',self.audit.save)


def close_own_child_before_footprint(run, writer, slot):
    pin=run.fixture.action('pin_child_close',slot_id=slot['slot_id'],instance_id=slot['instance_id'])['pin']
    trace={'pin':pin,'observations':[]};run.report['own_child_close_barrier']=trace;run.audit.save()
    raw=writer.call('slot_close',{'slot_id':slot['slot_id'],'operation_key':'recovery-scope-close','cleanup':False})
    closed=unpack(raw)['slot'];trace['close_response_state']=closed['state'];run.audit.save()
    def observed():
        records=unpack(writer.call('slot_list',{'limit':20}))['slots']
        public=next((item for item in records if item['slot_id']==slot['slot_id']),None)
        proof=run.fixture.action('poll_child_close',slot_id=slot['slot_id'])['barrier']
        value={'public_state':public.get('state') if public else None,'proof':proof}
        trace['observations'].append(value);run.audit.save()
        return bool(public and public['state']=='closed' and proof['ready'])
    common.wait_for(observed,timeout=90,label='exact own closed slot original wait/reader and production retirement')
    trace['completed_before_legacy_footprint']=True;run.audit.save()
    return trace


def native_cases(run,args):
    f=run.fixture;admin=run.drivers['admin'];writer=run.drivers['writer'];reader=run.drivers['reader']
    sg,_=common.portable_modules(run.package)
    with (run.work/'shared-gpu/.gpu-key').open('rb') as handle:key=handle.read(33)
    assert len(key)==32
    def preview(kind,identifier,eligible):
        before=f.footprint();raw=admin.call('recovery_preview',{'kind':kind,'record_id':identifier});after=f.footprint()
        assert after==before,'PREVIEW mutated full-byte journals/keys/config/artifacts or known control-lock live metadata; known lock bytes excluded'
        value=unpack(raw)
        assert set(value)=={'eligible','snapshot','preview_digest','preview','refusals'},value
        assert value['eligible'] is eligible,value
        if not eligible:assert value['snapshot'] is None and value['preview_digest'] is None and value['preview'] is None and value['refusals'],value
        else:assert value['snapshot']['kind']==kind and value['snapshot']['record_id']==identifier and not value['refusals'],value
        return value
    def store_delta(before,after,overlay=False):
        # Normal apply/replay audit appends are expected, never claimed as total FS zero.
        assert set(before)==set(after)
        added={}
        for name in before:
            if name=='operations':continue
            added[name]=require_retained_delta(before[name],after[name],overlay_allowed=overlay and name=='gpu')
        return {'new_storage_entries':added,'normal_operation_audit_changed':before['operations']!=after['operations']}
    def apply(value,kind,identifier):
        before=f.footprint();receipt=unpack(admin.call('recovery_apply',{'preview':value['preview'],'preview_digest':value['preview_digest']}));after=f.footprint()
        evidence=require_receipt(receipt,kind,identifier,key,sg.verify)
        payload=receipt['payload'];filename=hashlib.sha256(sg.encoded([kind,identifier,payload['snapshot']['record_digest']])).hexdigest()+'.json'
        durable_path=run.work/'shared-gpu/.recovery/receipts'/filename
        durable=json.loads(durable_path.read_text(encoding='utf-8'));assert durable==receipt
        require_receipt(durable,kind,identifier,key,sg.verify)
        evidence['durable_receipt']={'path':str(durable_path),'sha256':hashlib.sha256(durable_path.read_bytes()).hexdigest()}
        evidence['delta']=store_delta(before,after,overlay=True)
        return receipt,evidence
    def replay(value,receipt):
        before=f.footprint();again=unpack(admin.call('recovery_apply',{'preview':value['preview'],'preview_digest':value['preview_digest']}));after=f.footprint()
        assert again==receipt,'Replay must return the exact signed stable receipt'
        return store_delta(before,after,overlay=False)
    def authorization_and_missing():
        assert unpack(admin.call('write_lease_status'))['state']=='free'
        identifier='f'*64
        for actor in (writer,reader):expect_error(actor.call('recovery_preview',{'kind':'gpu_owner','record_id':identifier}),'ROLE_FORBIDDEN','RECOVERY_ADMIN_REQUIRED')
        for kind in KINDS:
            identifier_length=64 if kind.startswith('gpu_') else 16 if kind=='legacy_render' else 32
            preview(kind,'f'*identifier_length,False)
        assert f.action('scene')['scene_digest']==run.ready['scene_digest']
        return {'admin_unscoped_without_lease':True,'reader_writer_denied':True,'all_seven_missing_record_previews_nonmutating':True,
                'positive_native_coverage_not_all_seven':True}
    run.scenario('actual-MCP-authority-and-seven-existing-only-preview-denials',authorization_and_missing)
    def terminal_task():
        worker=f.action('spawn_owner',worker='terminal')['worker']
        task=f.action('finish_task',worker='terminal')['task'];assert task['event']=='finished'
        owner_before=preview('gpu_owner',worker['owner_key'],False)
        value=preview('gpu_task',task['task_key'],True)
        assert value['snapshot']['proof']['type']=='authenticated_task_terminal' and value['snapshot']['proof']['state']=='finished'
        assert value['snapshot']['proof']['identity']==task['identity']
        # Tamper/digest failures preserve storage; the ordinary audit is separate.
        for changed,digest in (({**value['preview'],'hmac_sha256':'0'*64},value['preview_digest']),(value['preview'],'0'*64)):
            before=f.footprint();raw=admin.call('recovery_apply',{'preview':changed,'preview_digest':digest});after=f.footprint()
            expect_error(raw,'PREVIEW_INVALID');store_delta(before,after)
        receipt,evidence=apply(value,'gpu_task',task['task_key']);evidence['replay']=replay(value,receipt)
        preview('gpu_owner',worker['owner_key'],False)
        projection=f.action('projection')
        assert worker['owner_key'] in projection['raw_owners'] and worker['owner_key'] not in projection['resolved_owners']
        assert projection['cpu_processes']['terminal']['pid']==worker['pid'] and projection['cpu_processes']['terminal']['alive'] is True
        assert task['task_key'] not in projection['raw_records'],'Finished task must remain the original terminal archive receipt'
        assert f.action('scene')['scene_digest']==run.ready['scene_digest']
        evidence.update(worker_lifetime_still_held=True,only_task_recovered=True,CPU_fixture_no_GPU=True,
                        replay_evidence_scope='stable signed replay with unchanged proof; unavailable-proof ordering belongs to explicit CPU adapter tests')
        return evidence
    run.scenario('finished-actual-CPU-task-while-original-worker-alive-only-task-recovery',terminal_task)
    def owner_exit():
        worker=f.action('spawn_owner',worker='orphan')['worker'];task=f.action('hold_task',worker='orphan')['task']
        assert task['event']=='running'
        live=f.action('projection');assert live['cpu_processes']['orphan']['pid']==worker['pid'] and live['cpu_processes']['orphan']['alive'] is True
        preview('gpu_owner',worker['owner_key'],False);preview('gpu_task',task['task_key'],False)
        stopped=f.action('stop_worker',worker='orphan',abrupt=True)
        assert stopped['exit']['confirmed_exit'] and stopped['exit']['stdout_eof_joined'] and stopped['exit']['stderr_eof_joined']
        assert stopped['same_file_identity']==worker['lifetime_identity']
        first=preview('gpu_owner',worker['owner_key'],True)
        assert first['snapshot']['proof']['type']=='armed_owner_lifetime_exit'
        assert first['snapshot']['proof']['lifetime_identity']==worker['lifetime_identity']
        added=f.action('add_dependency',worker='orphan')
        before=f.footprint();raw=admin.call('recovery_apply',{'preview':first['preview'],'preview_digest':first['preview_digest']});after=f.footprint()
        expect_error(raw,'PREVIEW_STALE');store_delta(before,after)
        current=preview('gpu_owner',worker['owner_key'],True)
        original_ledger=(run.work/'shared-gpu/ledger.json').read_bytes()
        receipt,evidence=apply(current,'gpu_owner',worker['owner_key'])
        assert (run.work/'shared-gpu/ledger.json').read_bytes()==original_ledger,'Owner recovery rewrote original raw ledger'
        evidence['replay']=replay(current,receipt)
        projection=f.action('projection')
        assert worker['owner_key'] in projection['raw_owners'] and worker['owner_key'] in projection['resolved_owners']
        assert projection['raw_records'][task['task_key']]=='running' and task['task_key'] in projection['resolved_tasks']
        assert added['task_key'] in projection['resolved_tasks']
        admission=f.action('post_resolution_admission',worker='orphan')
        assert admission['enqueue_refused']=='GPU_OWNER_RETIRED' and not admission['old_ticket_activation']['entered']
        assert (run.work/'shared-gpu/ledger.json').read_bytes()==original_ledger
        assert f.action('scene')['scene_digest']==run.ready['scene_digest']
        evidence.update(actual_original_wait_and_EOF=stopped['exit'],same_immutable_lifetime_identity=worker['lifetime_identity'],
                        dependency_CAS_stale_rejected=True,old_running_record_retained=True,post_resolution_admission_refused=True,
                        seam='actual enqueue for own exited/not-retired owner; metadata producer dependency CAS only, never dead-worker execution')
        return evidence
    run.scenario('actual-original-owner-exit-same-file-proof-stale-CAS-overlay-and-replay',owner_exit)
    def scoped_denial_and_legacy():
        # Actual product delegation, not an invented scoped admin principal.
        opened=unpack(writer.call('slot_open',{'source':'live','label':'recovery-scope-denial','gui':False,'ttl_minutes':5,'operation_key':'recovery-scope-open'}))['slot']
        def ready_slot():
            values=unpack(writer.call('slot_list',{'limit':20}))['slots']
            return next((item for item in values if item['slot_id']==opened['slot_id'] and item['state']=='ready'),None)
        slot=common.wait_for(ready_slot,timeout=120,label='actual delegated scoped child READY')
        scoped=Http(writer.children[slot['instance_id']],'recovery-actual-scoped-writer-http',run.audit)
        expect_error(scoped.call('recovery_preview',{'kind':'gpu_owner','record_id':'f'*64}),'ROLE_FORBIDDEN','CREDENTIAL_SCOPE_FORBIDDEN','RECOVERY_ADMIN_REQUIRED')
        close_own_child_before_footprint(run,writer,slot)
        legacy=f.action('unsupported_legacy');value=preview('legacy_render',legacy['record_id'],False)
        return {'actual_delegated_writer_scope_denied':True,'scoped_admin_not_fabricated':True,'old_nonterminal_unarmed_legacy_denied':value['refusals'],
                'other_adapter_positive_native_coverage':'not claimed; candidate/slot/slot_job/legacy_render/gpu_prior need separately approved real producer chains and CPU matrix'}
    run.scenario('actual-delegated-scope-denial-and-unsupported-old-legacy-chain',scoped_denial_and_legacy)


def selfcheck(temp_root):
    assert GUI_FLAGS==['--factory-startup','--disable-autoexec','--python-exit-code','1'] and len(KINDS)==7
    with tempfile.TemporaryDirectory(prefix='recovery-author-cpu-',dir=temp_root) as temporary:
        root=Path(temporary).resolve();assert root.parent==temp_root and root.name.startswith('recovery-author-cpu-')
        journal=root/'journal';journal.mkdir();original=journal/'original.json';original.write_text('{"state":"unresolved"}',encoding='utf-8')
        before=file_tree(journal);assert file_tree(journal)==before
        overlay=journal/'.recovery/receipts';overlay.mkdir(parents=True);(overlay/'cpu-only.json').write_text('{}',encoding='utf-8')
        after=file_tree(journal);assert require_retained_delta(before,after,overlay_allowed=True)
        try:require_retained_delta(before,after)
        except AssertionError:pass
        else:raise AssertionError('No-delta validator accepted new storage files')
        original.write_text('{"state":"changed"}',encoding='utf-8')
        try:require_retained_delta(before,file_tree(journal),overlay_allowed=True)
        except AssertionError:pass
        else:raise AssertionError('Retained-original validator accepted rewritten original')
        # Real held CoordinatorLock: exact recognized path observes metadata only.
        scheduler_module,_=common.portable_modules(ROOT/'addon/blender_ai_bridge')
        lock_module=importlib.import_module(scheduler_module.__package__+'.slot_lock')
        slot_root=root/'slot-locks';held=lock_module.CoordinatorLock(slot_root)
        try:
            live=file_tree(slot_root,'slot');entry=live['entries']['.coordinator-lock']
            assert entry['byte_hash_observed'] is False and entry['reason']=='protocol-held-lock'
            assert 'sha256' not in entry and entry['size_bytes']==1 and entry['metadata_before']==entry['metadata_after']
            assert file_tree(slot_root,'slot')==live
        finally:held.close()
        # Separate post-close byte observation, never treated as native exit proof.
        path=slot_root/'.coordinator-lock';after=path.stat()
        assert [after.st_dev,after.st_ino]==entry['identity'] and after.st_size==1 and path.read_bytes()==b'0'
        unrelated=root/'unrelated-locks';unknown=lock_module.CoordinatorLock(unrelated)
        try:
            if os.name=='nt':
                try:file_tree(unrelated,'candidate')
                except FootprintError as exc:
                    assert exc.diagnostic['operation']=='byte_hash' and exc.diagnostic['root_alias']=='candidate'
                    assert exc.diagnostic['relative_path']=='.coordinator-lock' and exc.diagnostic['exception_type']=='PermissionError'
                    assert type(exc.diagnostic['errno']) is int and (exc.diagnostic['winerror'] is None or type(exc.diagnostic['winerror']) is int)
                else:raise AssertionError('Unrelated actually locked file was skipped')
            else:
                # POSIX advisory locks do not deny read; exercise same error guard explicitly.
                with patch.object(Path,'read_bytes',side_effect=PermissionError(13,'PRIVATE_MUST_NOT_LEAK')):
                    try:file_tree(unrelated,'candidate')
                    except FootprintError as exc:assert 'PRIVATE_MUST_NOT_LEAK' not in str(exc)
                    else:raise AssertionError('Unrelated read error was skipped')
        finally:unknown.close()
        assert file_tree(unrelated,'candidate')['entries']['.coordinator-lock']['sha256']==hashlib.sha256(b'0').hexdigest()
        transaction=root/'gpu-locks'/'.transaction';transaction_lock=lock_module.CoordinatorLock(transaction)
        try:assert file_tree(transaction.parent,'gpu')['entries']['.transaction/.coordinator-lock']['byte_hash_observed'] is False
        finally:transaction_lock.close()
        assert known_control_lock('gpu','lifetimes/'+'a'*64+'.lock')
        for alias,relative in (('candidate','.coordinator-lock'),('gpu','.coordinator-lock'),('slot','nested/.coordinator-lock'),('gpu','lifetimes/'+'A'*64+'.lock'),('gpu','lifetimes/'+'a'*63+'.lock'),('gpu','other.lock')):
            assert not known_control_lock(alias,relative),(alias,relative)
        path.write_bytes(b'00')
        try:file_tree(slot_root,'slot')
        except FootprintError as exc:assert exc.diagnostic['operation']=='protocol_lock_shape'
        else:raise AssertionError('Known lock shape mismatch accepted')
        # Invoke the actual host error adapter without Blender or host main().
        from importlib import util
        import types
        spec=util.spec_from_file_location('_recovery_host_cpu_error',_TESTS/'recovery_host_blender.py')
        host=util.module_from_spec(spec)
        with patch.dict(sys.modules,{'bpy':types.ModuleType('bpy'),'addon_utils':types.ModuleType('addon_utils')}):
            spec.loader.exec_module(host)
        error=host.FootprintError('byte_hash','config','own.bin',PermissionError(13,'PRIVATE_MUST_NOT_LEAK'))
        response=host.fixture_failure(error)
        assert response['diagnostic']==error.diagnostic and response['error_type']=='FootprintError'
        assert 'PRIVATE_MUST_NOT_LEAK' not in json.dumps(response) and set(response['diagnostic'])=={'operation','root_alias','relative_path','exception_type','errno','winerror'}
        # Actual barrier predicates with explicit CPU doubles: no native exit claim.
        from contextlib import nullcontext
        owner={'family_epoch':'a'*32,'worker_epoch':'b'*32};slot_id='c'*32
        scheduler_root=root/'barrier-scheduler';life=scheduler_root/'lifetimes'/('d'*64+'.lock')
        life.parent.mkdir(parents=True);life.write_bytes(b'0');info=life.stat()
        binding={'owner_identity':owner,'lifetime_identity':[info.st_dev,info.st_ino],'scheduler_epoch':'cpu'}
        row={'slot_id':slot_id,'instance_id':'cpu-instance','pid':90001,'state':'ready','recovery_binding':binding}
        process=Mock(pid=90001);process.poll.return_value=None;process.wait.return_value=0
        reader=Mock();reader.is_alive.return_value=True
        owned={'phase':'running','process':process,'reader':reader,'gpu_identity':owner}
        scheduler=types.SimpleNamespace(root=scheduler_root,epoch='cpu',owner_key=lambda identity:'d'*64,
            _lock=lambda:nullcontext(),_read=Mock(return_value={'owners':{}}),
            _receipt=Mock(return_value={'identity':owner,'state':'retired'}))
        authority=types.SimpleNamespace(shared=scheduler,shared_owners={slot_id:owner},retired=set(),epoch='authority',queue=[],lease=None)
        manager=types.SimpleNamespace(lock=threading.RLock(),active={slot_id:owned},authority=authority,
                                     db=types.SimpleNamespace(read=lambda identifier:copy.deepcopy(row)),jobs=lambda:[])
        pin=host.pin_child_close(manager,scheduler,slot_id,'cpu-instance',[process])
        assert pin['process'] is process and pin['reader'] is reader
        assert not host.poll_child_close(manager,scheduler,pin)['ready'];process.wait.assert_not_called()
        process.poll.return_value=0
        assert not host.poll_child_close(manager,scheduler,pin)['ready']  # exited, reader pending
        reader.is_alive.return_value=False;row.update(state='closed',exit_code=0)
        authority.shared_owners.clear();authority.retired.add(slot_id)
        assert not host.poll_child_close(manager,scheduler,pin)['ready']  # closed but still active
        scheduler._receipt.assert_not_called()  # no early global proof/footprint on active child
        manager.active.clear();row['recovery_binding']={**binding,'owner_identity':{'family_epoch':'e'*32,'worker_epoch':'b'*32}}
        assert not host.poll_child_close(manager,scheduler,pin)['ready']
        row['recovery_binding']=binding
        scheduler._receipt.return_value={'identity':{'family_epoch':'e'*32,'worker_epoch':'b'*32},'state':'retired'}
        assert not host.poll_child_close(manager,scheduler,pin)['ready']
        scheduler._receipt.return_value={'identity':owner,'state':'retired'}
        scheduler._read.return_value={'owners':{'d'*64:{}}}
        assert not host.poll_child_close(manager,scheduler,pin)['ready']
        scheduler._read.return_value={'owners':{}}
        row['slot_id']='e'*32
        assert not host.poll_child_close(manager,scheduler,pin)['ready']
        row['slot_id']=slot_id;owned['reader']=Mock()
        assert not host.poll_child_close(manager,scheduler,pin)['ready']
        owned['reader']=reader;scheduler._receipt.return_value=None
        assert not host.poll_child_close(manager,scheduler,pin)['ready']
        scheduler._receipt.return_value={'identity':owner,'state':'retired'}
        proof=host.poll_child_close(manager,scheduler,pin);assert proof['ready'] and all(proof['checks'].values())
        process.wait.assert_called_with(timeout=0);reader.join.assert_called_with(timeout=0)
        # The driver must await the retained proof even if slot_list is already closed.
        calls=[];pending={'ready':False,'checks':{'manager_active_absent':False}}
        ready={'ready':True,'checks':{'manager_active_absent':True}}
        proof_values=iter((pending,ready))
        fixture=Mock()
        def action(name,**kwargs):
            calls.append(name)
            if name=='pin_child_close':return {'pin':{'slot_id':slot_id,'instance_id':'cpu-instance','pid':90001}}
            assert name=='poll_child_close';return {'barrier':next(proof_values)}
        fixture.action.side_effect=action
        run=types.SimpleNamespace(fixture=fixture,report={},audit=Mock())
        writer=Mock()
        writer.call.side_effect=lambda name,args:{'result':{'structuredContent':{'slot':{'state':'closing'}} if name=='slot_close' else {'slots':[{'slot_id':slot_id,'state':'closed'}]}}}
        def wait_for(predicate,**kwargs):
            assert predicate() is False and not run.report['own_child_close_barrier'].get('completed_before_legacy_footprint')
            fixture.footprint.assert_not_called()
            assert predicate() is True
            return True
        with patch.object(common,'wait_for',side_effect=wait_for):
            close_own_child_before_footprint(run,writer,{'slot_id':slot_id,'instance_id':'cpu-instance'})
        assert run.report['own_child_close_barrier']['completed_before_legacy_footprint'] is True
        assert calls==['pin_child_close','poll_child_close','poll_child_close'];fixture.footprint.assert_not_called()
        report={'status':'failed','calls':[],'cleanup':[],'cleanup_errors':[],'package_before':{}}
        audit=Audit(root/'report.json',report);run=Run(root,root/'unused',root/'package',audit)
        bad=Mock();bad.agent='bad';bad.close.side_effect=RuntimeError('owned proxy failure')
        good=Mock();good.agent='good';good.close.return_value={'confirmed_exit':True,'reader_stopped':True};run.proxies=[good,bad]
        fixture=Mock(paths=[],post_attempts=[]);fixture.close.side_effect=RuntimeError('owned fixture failure');fixture.thread.is_alive.return_value=False;run.queue_fixture=fixture
        with patch.object(common,'manifest',return_value={}):
            try:
                try:raise ValueError('original-setup-error')
                finally:run.cleanup()
            except ValueError as exc:assert str(exc)=='original-setup-error'
        good.close.assert_called_once();bad.close.assert_called_once();fixture.close.assert_called_once()
        assert len(report['cleanup_errors'])==2 and (root/'report.json').is_file()
    print('RECOVERY_AUTHOR_CPU_SELFCHECK_PASS: actual held CoordinatorLock metadata-only + unrelated locked-file safe failure + post-close bytes/scopes/shape; retained-own-child close barrier negatives/positive + no early footprint; manifests/original retention/overlay-only delta/best-effort cleanup; no process/native/GPU execution')
    return 0


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--selfcheck',action='store_true');parser.add_argument('--cpu-worker',nargs=5,metavar=('PACKAGE','SHARED_ROOT','OWN_WORK','TEMP_ROOT','PARENT_ID'))
    source=parser.add_mutually_exclusive_group();source.add_argument('--zip',type=Path);source.add_argument('--addon-root',type=Path)
    parser.add_argument('--prepare-only',action='store_true');parser.add_argument('--allow-native-recovery-window',action='store_true')
    parser.add_argument('--temp-root',type=Path);parser.add_argument('--output-root',type=Path)
    parser.add_argument('--expected-version');parser.add_argument('--expected-zip-sha256');parser.add_argument('--python',default=sys.executable)
    parser.add_argument('--blender',type=Path,default=Path(r'C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe'))
    args=parser.parse_args()
    if args.cpu_worker:return cpu_worker(*args.cpu_worker)
    if args.temp_root is None or not args.temp_root.is_absolute():parser.error('--temp-root must be an explicit absolute directory')
    if args.output_root is not None and not args.output_root.is_absolute():parser.error('--output-root must be absolute')
    common.native_parent_identity(args.temp_root)
    if args.selfcheck:return selfcheck(args.temp_root)
    if not (args.zip or args.addon_root):parser.error('Choose exact ZIP or prepare-only source package')
    if not args.prepare_only and not (args.allow_native_recovery_window and args.zip and args.expected_version and args.expected_zip_sha256):parser.error('Native needs root grant and independently frozen ZIP/version/SHA')
    identifier=time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:10]
    if args.output_root is not None:
        artifact=args.output_root.absolute();identifier=artifact.name;common.create_native_output(artifact)
    else:
        artifact=ARTIFACTS/identifier;artifact.parent.mkdir(parents=True,exist_ok=True);common.create_native_output(artifact)
    work=args.temp_root/('recovery-native-'+identifier)
    report={'status':'preparing','native_run':False,'runtime_qualified':False,'runner_pid':os.getpid(),'run_id':identifier,
            'temp_root':str(args.temp_root),'artifact_root':str(artifact),'work_root':str(work),
            'footprint_evidence_limit':'Live before/after fully hashes ordinary journals/keys/config/artifacts/receipts; exact protocol control locks ONLY metadata dev/ino/size/mtime before+after, byte_hash_observed=false, not exit evidence',
            'calls':[],'scenarios':[],'cleanup':[],'cleanup_errors':[],
            'coverage':{'positive_native_kinds':['gpu_task','gpu_owner'],'missing_record_preview_denials':list(KINDS),
                        'other_positive_adapter_chains':'CPU matrix only unless separately authorized real producer recipes added',
                        'proof_unavailable_replay_ordering':'CPU adapter tests; native replay asserts stable receipt and no new recovery storage delta'},
            'scope':'actual MCP + actual own CPU OS lifetimes, no GPU/rendering/owner-profile mutation; apply audit appends reported separately'}
    audit=Audit(artifact/'report.json',report);run=None
    try:
        audit.save();package,version,digest=common.prepare_package(args,artifact)
        report.update(package=str(package),version=version,zip_sha256=digest,package_before=common.manifest(package),status='prepared');audit.save()
        if args.prepare_only:print(json.dumps({'report':str(audit.path),'native_run':False,'status':'prepared'}));return 0
        report.update(native_run=True,status='running');run=Run(artifact,work,package,audit);run.launch(args);native_cases(run,args)
        report['status']='passed' if report['scenarios'] and all(row['status']=='passed' for row in report['scenarios']) else 'failed'
    except BaseException as exc:report.update(status='failed',error_type=type(exc).__name__);raise
    finally:
        if run is not None:run.cleanup()
        else:audit.save()
    print(json.dumps({'report':str(audit.path),'status':report['status'],'work_root':str(work)}));return 0 if report['status']=='passed' else 1


if __name__=='__main__':raise SystemExit(main())
