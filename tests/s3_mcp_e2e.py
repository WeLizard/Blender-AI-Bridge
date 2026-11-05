# SPDX-License-Identifier: GPL-3.0-or-later
"""S3 native AUTHOR harness. External Python --selfcheck/--prepare-only need no Blender.

Native requires explicit root GPU grant. The private master runs minimized GUI for
real undo/redo/timers; all product children remain factory headless. PNG evidence
is signature/dimensions/hash only, never visual-quality acceptance.
"""
from __future__ import annotations
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import subprocess
import struct
import sys
import tempfile
import threading
import time
import uuid
import zlib
from unittest.mock import Mock, patch
import shared_gpu_mcp_e2e as common

ROOT=Path(__file__).resolve().parents[1]
ARTIFACTS=ROOT/'.studio-cache/s3-20261105/native'
GUI_FLAGS=['--factory-startup','--disable-autoexec','--python-exit-code','1']
META='blender_ai_bridge/write_context'
NONCE='blender_ai_bridge/acquire_nonce'


def atomic_json(path,value):
    temporary=path.with_suffix('.writing')
    temporary.write_text(json.dumps(value,indent=2),encoding='utf-8');temporary.replace(path)


class Audit:
    def __init__(self,path,report):
        self.path=path;self.report=report;self.lock=threading.RLock();self.secrets=set()
    def register_secret(self,value):
        if isinstance(value,str) and value:
            with self.lock:self.secrets.add(value)
    def check_public(self,value,surface):
        raw=value if isinstance(value,str) else json.dumps(value,sort_keys=True,default=str)
        with self.lock:known_secrets=tuple(self.secrets)
        if any(secret in raw for secret in known_secrets):raise AssertionError('SECRET_IN_PUBLIC_SURFACE: '+surface)
        if '_bridge_private' in raw or 'lease_token' in raw:raise AssertionError('PRIVATE_KEY_IN_PUBLIC_SURFACE: '+surface)
    def save(self):
        with self.lock:atomic_json(self.path,self.report)
    def record(self,event):
        self.check_public(event,'audit input')
        with self.lock:
            identity=(event['agent'],event.get('request_id'),event['method'])
            old=next((row for row in self.report['calls'] if (row['agent'],row.get('request_id'),row['method'])==identity),None)
            if old is None:self.report['calls'].append(dict(event))
            else:old.update(event)
            counts={'requests':0,'responses':0,'notifications':0,'tool_calls':0,'by_tool':{}}
            for row in self.report['calls']:
                counts['notifications' if row.get('request_id') is None else 'requests']+=1
                counts['responses']+=row.get('phase')=='response'
                if row['method']=='tools/call':
                    counts['tool_calls']+=1;name=row['tool'];counts['by_tool'][name]=counts['by_tool'].get(name,0)+1
            self.report['mcp_counts']=counts;self.save()
    def public_result(self,raw,surface):
        self.check_public(raw,surface)
        def compact(value):
            if isinstance(value,dict):
                if value.get('type')=='image' and 'data' in value:return {'type':'image','mimeType':value.get('mimeType'),'base64_sha256':hashlib.sha256(value['data'].encode()).hexdigest()}
                return {key:compact(item) for key,item in value.items()}
            if isinstance(value,list):return [compact(item) for item in value]
            return value
        return compact(raw)


class Mcp(common.McpProcess):
    def __init__(self,package,python,instance,env,agent,audit):
        self.s3_audit=audit
        super().__init__(package,python,instance,'s3-identical-client-label',env,agent,audit=audit.record)
    def _read_stdout(self):
        try:
            for line in self.process.stdout:
                self.s3_audit.check_public(line,'proxy stdout');self.responses.put(json.loads(line))
        except BaseException as exc:self.responses.put({'_reader_error':type(exc).__name__+': '+str(exc)})
        finally:self.responses.put(None)


def unpack(raw):
    if 'error' in raw:raise AssertionError(raw['error'])
    result=raw.get('result') or {}
    if result.get('isError'):raise AssertionError(result.get('structuredContent') or result)
    data=result.get('structuredContent');assert isinstance(data,dict),raw
    return data.get('data',data) if data.get('status') in {'complete','partial'} else data


def expect_error(raw,*codes):
    text=json.dumps(raw,sort_keys=True)
    assert 'error' in raw or (raw.get('result') or {}).get('isError'),raw
    assert any(code in text for code in codes),text
    return {'expected_codes':list(codes),'observed_denial':True}


def assert_same_family_cancel(job, expected_id, records, receipts=(), *, first_id=None,
                              terminal=False, render_directory_exists=False):
    """Same-family FIFO may not publish a non-head global ticket at all.

    Withdrawal may idempotently publish then cancel it. Such a signed terminal
    receipt is valid evidence; offered/running work or a latent queued ticket is not.
    """
    assert job.get('job_id')==expected_id,job
    assert job.get('started_at') is None and job.get('progress') is None and job.get('result') is None,job
    assert not render_directory_exists,'Cancelled job created a render workspace'
    matching=[item for item in records if item['identity']['task_id']==expected_id]
    assert not any(item['state'] in {'offered','running','cancel_requested'} for item in matching),matching
    for receipt in receipts:
        assert receipt['identity']['task_id']==expected_id and receipt['state']=='cancelled',receipt
    if terminal:
        assert job['state']=='cancelled' and job.get('cancel_requested'),job
        assert all(item['state']=='cancelled' for item in matching),'Cancelled job retained a runnable global ticket'
    else:
        assert job['state']=='queued' and first_id is not None,job
        assert any(item['identity']['task_id']==first_id and item['state']=='running' for item in records),'Exact first job no longer globally running'
    return {'job_id':expected_id,'local_state':job['state'],'started_at':job.get('started_at'),
            'progress':job.get('progress'),'result':job.get('result'),'render_directory_exists':render_directory_exists,
            'global_records':matching,'global_terminal_receipts':list(receipts)}


def inspect_png_header(raw):
    """Header/IHDR/CRC evidence only; does not decode pixels or assess visual quality."""
    info={'size_bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest(),
          'signature_valid':raw[:8]==b'\x89PNG\r\n\x1a\n','ihdr_valid':False,'dimensions':None,
          'evidence_limit':'PNG signature and IHDR dimensions/CRC only; no full image or visual-quality acceptance'}
    if len(raw)>=33 and raw[8:12]==struct.pack('>I',13) and raw[12:16]==b'IHDR':
        info['dimensions']=list(struct.unpack('>II',raw[16:24]))
        info['ihdr_valid']=zlib.crc32(raw[12:29]) & 0xffffffff == struct.unpack('>I',raw[29:33])[0]
    return info


def require_requested_png(info,expected=(256,256)):
    assert info.get('decode_valid',True) and info['signature_valid'] and info['ihdr_valid'],info
    assert info['dimensions']==list(expected),info
    return info


class Http:
    """Trusted native transport. Private context stays in memory, never audit."""
    def __init__(self,credential,agent,audit):
        self.credential=dict(credential);self.agent=agent;self.audit=audit;self.context={};self.children={};self.counter=0
        self.lock=threading.Lock();audit.register_secret(credential['credential'])
    def request(self,method='POST',path='/rpc',payload=None):
        connection=http.client.HTTPConnection('127.0.0.1',self.credential['port'],timeout=8)
        try:
            headers={'Authorization':'Bearer '+self.credential['credential'],'X-Blender-AI-Host-Epoch':self.credential['host_epoch'],
                     'Content-Type':'application/json','X-Blender-AI-Client':json.dumps({'client_key':'s3-identical-client-label','name':'claimed-admin','version':'1'})}
            connection.request(method,path,json.dumps(payload) if payload is not None else None,headers)
            response=connection.getresponse();raw=response.read();status=response.status
        finally:connection.close()
        try:body=json.loads(raw)
        except ValueError:body={'error':'non-JSON response','body_sha256':hashlib.sha256(raw).hexdigest()}
        private=body.pop('_bridge_private',{})
        context=private.get('write_context')
        if context:
            self.audit.register_secret(context.get('lease_token'))
            with self.lock:self.context=dict(context)
        for instance,child in private.get('child_credentials',{}).items():
            self.audit.register_secret(child['credential']);self.children[instance]=child
        self.audit.check_public(body,'HTTP public response');return status,body
    def call(self,tool,arguments=None,*,meta=None,context=None):
        with self.lock:self.counter+=1;identifier=self.counter
        metadata={'blender_ai_bridge/client':{'client_key':'s3-identical-client-label','name':'claimed-admin','version':'1'}}
        captured=dict(self.context if context is None else context)
        if captured:metadata[META]=captured
        if tool=='write_lease_acquire':
            nonce=secrets.token_hex(24);self.audit.register_secret(nonce);metadata[NONCE]=nonce
        metadata.update(meta or {})
        event={'agent':self.agent,'transport':'HTTP','method':'tools/call','request_id':identifier,'tool':tool,'phase':'sent',
               'call_identity':{k:v for k,v in (arguments or {}).items() if k in {'job_id','slot_id','operation_key'}},'sent_time_ns':time.monotonic_ns()}
        self.audit.record(event)
        status,raw=self.request(payload={'jsonrpc':'2.0','id':identifier,'method':'tools/call','params':{'name':tool,'arguments':arguments or {},'_meta':metadata}})
        event.update(phase='response',http_status=status,response=self.audit.public_result(raw,'MCP HTTP result'),response_time_ns=time.monotonic_ns());self.audit.record(event)
        if tool=='write_lease_release' and 'error' not in raw:self.context={}
        return raw


class Fixture:
    def __init__(self,base):self.base=base;self.counter=0;self.lock=threading.Lock()
    def action(self,action):
        with self.lock:self.counter+=1;identifier='%06d'%self.counter
        channel='cpu-commands' if action=='revoke_volatile' else 'commands'
        atomic_json(self.base/channel/(identifier+'.json'),{'action':action});target=self.base/'responses'/(identifier+'.json')
        common.wait_for(target.exists,timeout=15,label='fixture control '+action)
        result=json.loads(target.read_text(encoding='utf-8'));assert result.get('status')!='failed',result
        return result,identifier
    def state(self):return self.action('state')[0]


class Run:
    def __init__(self,root,work,package,audit):
        self.root=root;self.work=work;self.package=package;self.audit=audit;self.report=audit.report
        self.host=None;self.log=None;self.proxies=[];self.fixture_server=None;self.pool=ThreadPoolExecutor(max_workers=4)
        self.futures=[];self.monitor=None;self.monitor_stop=threading.Event();self.samples=[];self.scheduler=None
    def launch(self,args):
        parent_identity=common.native_parent_identity(args.temp_root)
        self.work.mkdir(exist_ok=False);common.validate_native_run(self.work,args.temp_root,'s3-native-',parent_identity)
        self.base=self.work/'master';self.base.mkdir()
        self.fixture_server=common.QueueFixture()
        self.env=common.make_env(self.base,self.work/'shared-gpu',self.work/'discovery','http://127.0.0.1:'+str(self.fixture_server.server_address[1]))
        assert not any(key.startswith('BLENDER_AI_BRIDGE_') and ('CREDENTIAL' in key or 'INSTANCE' in key) for key in self.env)
        (self.work/'discovery').mkdir()
        command=[str(args.blender.resolve()),*GUI_FLAGS,'--python',str(ROOT/'tests/s3_host_blender.py'),'--',str(self.base),str(self.package),str(args.temp_root),json.dumps(parent_identity)]
        if os.name!='nt':raise RuntimeError('GUI minimization needs reviewed platform launch options')
        startup=subprocess.STARTUPINFO();startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW;startup.wShowWindow=7  # SW_SHOWMINNOACTIVE
        self.log=(self.root/'master.log').open('w',encoding='utf-8')
        self.host=subprocess.Popen(command,cwd=self.base,env=self.env,stdout=self.log,stderr=subprocess.STDOUT,startupinfo=startup,creationflags=0x00000008)
        self.report.update(host_command=command,host_pid=self.host.pid,gui_show_command='SW_SHOWMINNOACTIVE');self.audit.save()
        ready=self.base/'ready.json'
        def host_ready():
            assert self.host.poll() is None,'Own host exited before ready'
            return ready.exists()
        common.wait_for(host_ready,timeout=90,label='S3 own GUI ready')
        self.ready=json.loads(ready.read_text(encoding='utf-8'));self.report['host']=self.ready;self.fixture=Fixture(self.base)
        self.drivers={};self.sessions={}
        for alias in ('writer','rival','reader','volatile','delegator'):
            path=self.base/(alias+'.credential.json');credential=json.loads(path.read_text(encoding='utf-8'))
            self.drivers[alias]=Http(credential,alias+'-http',self.audit)
            env=dict(self.env);env['BLENDER_AI_BRIDGE_CREDENTIAL_FILE']=str(path)
            proxy=Mcp(self.package,args.python,self.ready['instance_id'],env,alias+'-stdio',self.audit)
            self.proxies.append(proxy);self.sessions[alias]=proxy
        admin_path=common.wait_for(lambda:next((p for p in (self.work/'discovery').glob('*.json')),None),label='private admin discovery')
        admin=json.loads(admin_path.read_text(encoding='utf-8'))
        self.drivers['admin']=Http({'instance_id':admin['instance_id'],'host_epoch':admin['host_epoch'],'port':admin['port'],'credential':admin['token']},'admin-http',self.audit)
        proxy=Mcp(self.package,args.python,self.ready['instance_id'],dict(self.env),'admin-stdio',self.audit);self.proxies.append(proxy);self.sessions['admin']=proxy
        sg,_=common.portable_modules(self.package);self.scheduler=sg.Scheduler(self.work/'shared-gpu')
        def monitor():
            try:
                while not self.monitor_stop.wait(0.02):
                    with self.scheduler._lock():document=self.scheduler._read()
                    active=list(document['records'].values());assert sum(r['state'] in sg.BLOCKING for r in active)<=1,active
                    self.samples.append({'time_ns':time.monotonic_ns(),'records':active})
            except BaseException as exc:self.report['monitor_error']=type(exc).__name__+': '+str(exc)
        self.monitor=threading.Thread(target=monitor,name='s3-ledger-monitor');self.monitor.start();self.audit.save()
    def async_call(self,driver,name,args=None,**kwargs):
        future=self.pool.submit(driver.call,name,args,**kwargs);self.futures.append(future);return future
    def acquire(self,driver,ttl=120):
        target=unpack(driver.call('observe_write_context'));unpack(driver.call('write_lease_acquire',{'scene_id':target['scene_id'],'expected_revision':target['revision'],'ttl_seconds':ttl}));return target
    def release(self,driver):
        if driver.context:return driver.call('write_lease_release')
    def scenario(self,name,function):
        row={'name':name,'status':'running'};self.report['scenarios'].append(row);self.audit.save()
        try:row['evidence']=function();row['status']='passed'
        except BaseException as exc:
            row.update(status='failed',error=type(exc).__name__+': '+str(exc))
            if isinstance(exc,(KeyboardInterrupt,SystemExit)):raise
        finally:
            for driver in getattr(self,'drivers',{}).values():
                if driver.context:
                    try:self.release(driver)
                    except BaseException:pass
            self.audit.save()
    def cleanup(self):
        def attempt(label,fn):
            try:return fn()
            except BaseException as exc:
                self.report['cleanup_errors'].append({'resource':label,'error':type(exc).__name__+': '+str(exc)});self.report['status']='failed'
        try:
            if hasattr(self,'fixture'):attempt('resume',lambda:self.fixture.action('resume'))
            for proxy in reversed(self.proxies):
                result=attempt('proxy:'+proxy.agent,proxy.close);self.report['cleanup'].append({'proxy':proxy.agent,**(result or {})})
            if self.host is not None:
                attempt('host stop marker',lambda:(self.base/'stop').touch())
                def stop():
                    try:self.host.wait(timeout=45)
                    except subprocess.TimeoutExpired:
                        self.host.terminate()
                        try:self.host.wait(timeout=15)
                        except subprocess.TimeoutExpired:self.host.kill();self.host.wait(timeout=10)
                    self.report['cleanup'].append({'host_pid':self.host.pid,'exit_code':self.host.returncode,'confirmed_exit':self.host.poll() is not None})
                attempt('own host retained Popen',stop)
            if self.log is not None:attempt('host logfile',self.log.close)
            if self.scheduler is not None:
                def lifetimes():
                    def gone():
                        self.scheduler.recover_all()
                        with self.scheduler._lock():return not self.scheduler._read()['owners']
                    common.wait_for(gone,timeout=90,label='all S3 exact lifetimes exited');self.report['all_lifetimes_exit_proven']=True
                attempt('exact lifetimes',lifetimes)
        finally:
            try:
                self.monitor_stop.set()
                if self.monitor is not None:attempt('monitor join',lambda:self.monitor.join(timeout=5))
                self.report['monitor_stopped']=self.monitor is None or not self.monitor.is_alive();self.report['ledger_samples']=self.samples
            finally:
                try:
                    if self.fixture_server is not None:
                        attempt('own queue fixture',self.fixture_server.close)
                        self.report['queue_fixture']={'gets':self.fixture_server.paths,'posts':self.fixture_server.post_attempts,'thread_stopped':not self.fixture_server.thread.is_alive()}
                finally:
                    attempt('thread pool',lambda:self.pool.shutdown(wait=False,cancel_futures=True))
                    def validate():
                        self.report['futures_finished']=all(f.done() for f in self.futures)
                        self.report['package_unchanged']=common.manifest(self.package)==self.report['package_before']
                        stopped=self.base/'stopped.json' if hasattr(self,'base') else None
                        if stopped is not None and stopped.exists():self.report['host_stopped']=json.loads(stopped.read_text(encoding='utf-8'))
                        if not self.report['monitor_stopped'] or self.report.get('monitor_error') or not self.report['futures_finished'] or not self.report['package_unchanged']:self.report['status']='failed'
                        if self.report.get('native_run') and self.report['status']=='passed':
                            assert self.report.get('all_lifetimes_exit_proven')
                            assert self.report.get('host_stopped',{}).get('children_exited')
                            assert not self.report['host_stopped'].get('cleanup_errors')
                            assert self.report['host_stopped'].get('fixture_thread_stopped')
                            assert self.fixture_server is not None and not self.fixture_server.post_attempts and not self.fixture_server.thread.is_alive()
                            assert all(c.get('confirmed_exit') and (not c.get('proxy') or c.get('reader_stopped')) for c in self.report['cleanup'])
                        self.audit.check_public(self.report,'final public report')
                    attempt('final validation',validate);attempt('durable final report',self.audit.save)


def native_scenarios(run,args):
    d=run.drivers;s=run.sessions;f=run.fixture
    def roles():
        before=f.state()['fingerprint'];unpack(s['reader'].call('scene_overview',{}))
        for alias in ('reader','writer'):
            expect_error(s[alias].call('execute_bpy_script',{'code':'result = 1','read_only':True}),'ROLE_FORBIDDEN')
            expect_error(d[alias].call('ui_act',{'action':'workspace.set'}),'ROLE_FORBIDDEN')
            expect_error(d[alias].call('grant_credential',{}),'TOOL_EFFECT_UNKNOWN')
        for alias in ('writer','admin'):expect_error(s[alias].call('place_camera',{'name':'S3DeniedCamera'}),'LEASE_REQUIRED')
        expect_error(s['reader'].request('tools/call',{'name':'scene_overview','arguments':{},'_meta':{META:{}}}),'RESERVED_META')
        expect_error(d['reader'].call('place_camera',{'name':'S3DeniedCamera'},meta={'blender_ai_bridge/client':{'client_key':'admin','name':'admin','version':'1','role':'admin'}}),'ROLE_FORBIDDEN')
        target=run.acquire(d['writer'])
        expect_error(d['rival'].call('write_lease_acquire',{'scene_id':target['scene_id'],'expected_revision':target['revision']}),'LEASE_HELD')
        fake=dict(d['writer'].context);fake['lease_token']=secrets.token_hex(24)
        expect_error(d['writer'].call('place_camera',{'name':'S3DeniedCamera'},context=fake),'LEASE_INVALID')
        expect_error(d['rival'].call('place_camera',{'name':'S3DeniedCamera'},context=d['writer'].context),'LEASE_INVALID')
        for tool in ('open_recent_project','restore_checkpoint'):
            pending=f.state()['pending'];expect_error(d['writer'].call(tool,{}),'LEASE_UNSUPPORTED_DEFERRED_EFFECT');assert f.state()['pending']==pending
        assert f.state()['fingerprint']==before
        # Health, per-principal calls, public proxy output and discovery are checked
        # before sanitization. Discovery legitimately contains only baseline ADMIN token.
        for driver in d.values():
            status,health=driver.request('GET','/health');assert status==200;run.audit.check_public(health,'health')
        weak_secrets={value for value in run.audit.secrets if value!=d['admin'].credential['credential']}
        for path in (run.work/'discovery').glob('*.json'):
            raw=path.read_text(encoding='utf-8');assert not any(value in raw for value in weak_secrets),'Weak secret in admin discovery'
        run.release(d['writer'])
        observed=unpack(s['writer'].call('observe_write_context',{}))
        unpack(s['writer'].call('write_lease_acquire',{'scene_id':observed['scene_id'],'expected_revision':observed['revision']}))
        unpack(s['writer'].call('place_camera',{'name':'S3Camera','location':[7,-8,6]}))
        unpack(s['writer'].call('write_lease_release',{}))
        return {'weak_stdio_acquire_write_release':True,'reader_inspect':True,'labels_do_not_grant':True,'missing_lease_admin_denied':True,'competition_wrong_token_and_foreign_lease_denied':True,'deferred_denied_before_queue':True,'no_scene_effects':True}
    run.scenario('principals-roles-leases-and-deferred',roles)
    def stable_writes():
        run.acquire(d['writer'])
        for index in range(3):
            unpack(d['writer'].call('place_camera',{'name':'S3Camera','location':[7+index*0.1,-8,6],'look_at':[3.25,0,0]}));f.action('settle')
        return {'ordinary_consecutive_own_writes':3,'no_auto_reacquire_between_writes':True}
    run.scenario('ordinary-own-writes-settle-stable',stable_writes)
    def conflict(action):
        target=run.acquire(d['writer']);result,_=f.action(action);assert result['status']=='completed',result
        assert result['depsgraph_events_after']>result['depsgraph_events_before'],result
        expect_error(d['writer'].call('place_camera',{'name':'S3DeniedCamera'}),'STALE_OBSERVATION','LEASE_TARGET_CHANGED','LEASE_EXPIRED','SCENE_NOT_FOUND')
        assert f.state()['fingerprint']==result['fingerprint']
        return {'manual_action':action,'old_context_denied':True,'target_before':target,'actual_depsgraph_events':result['depsgraph_events_after']-result['depsgraph_events_before']}
    for action in ('bone_edit','unsampled','shared_mesh','shared_material'):
        run.scenario('external-revision-'+action,lambda action=action:conflict(action))
    def scene_ids():
        first=unpack(d['reader'].call('observe_write_context'));f.action('rename_scene')
        renamed=unpack(d['reader'].call('observe_write_context',{'scene_id':first['scene_id']}));assert renamed['scene_id']==first['scene_id']
        f.action('activate_shared');second=unpack(d['reader'].call('observe_write_context'))
        for action in ('shared_mesh','shared_material'):
            baseline_first=unpack(d['reader'].call('observe_write_context',{'scene_id':first['scene_id']}))
            baseline_second=unpack(d['reader'].call('observe_write_context',{'scene_id':second['scene_id']}))
            f.action(action)
            changed_first=unpack(d['reader'].call('observe_write_context',{'scene_id':first['scene_id']}))
            changed_second=unpack(d['reader'].call('observe_write_context',{'scene_id':second['scene_id']}))
            assert changed_first['revision']!=baseline_first['revision'] and changed_second['revision']!=baseline_second['revision']
        f.action('delete_target');expect_error(d['reader'].call('observe_write_context',{'scene_id':second['scene_id']}),'SCENE_NOT_FOUND')
        f.action('load_copy');after=unpack(d['reader'].call('observe_write_context'));assert after['document_epoch']!=first['document_epoch']
        return {'rename_scene_id_stable':True,'two_scene_shared_datablock_conflicts':True,'deleted_target_invalid':True,'load_document_epoch_changed':True}
    run.scenario('scene-identity-shared-data-and-real-load',scene_ids)
    def undo_redo():
        prepared,_=f.action('undo_fixture');assert prepared['status']=='completed',prepared
        before=unpack(d['reader'].call('observe_write_context'));undo,_=f.action('undo');assert undo['status']=='completed',undo
        after=unpack(d['reader'].call('observe_write_context'));assert after['document_epoch']!=before['document_epoch']
        redo,_=f.action('redo');assert redo['status']=='completed',redo
        final=unpack(d['reader'].call('observe_write_context'));assert final['document_epoch']!=after['document_epoch']
        return {'actual_undo':undo,'actual_redo':redo}
    run.scenario('actual-undo-redo-epochs',undo_redo)
    def queued(action,ttl):
        run.acquire(d['writer'],ttl=ttl);f.action('pause');expected=f.state()['fingerprint']
        future=run.async_call(d['writer'],'place_camera',{'name':'S3QueuedDenied'})
        common.wait_for(lambda:f.state()['pending']>=1,timeout=5,label='actual queued bridge call')
        if action:expected=f.action(action)[0]['fingerprint']
        else:time.sleep(1.15)
        f.action('resume');raw=future.result(timeout=10)
        expect_error(raw,'LEASE_EXPIRED','STALE_OBSERVATION','LEASE_REQUIRED')
        assert f.state()['fingerprint']==expected
        return {'actual_enqueue_before_manual_action':True,'manual_action':action,'expiry':not bool(action),'no_effects':True}
    run.scenario('queued-expiry-no-effects',lambda:queued(None,1))
    run.scenario('queued-manual-bone-change-refused-at-start',lambda:queued('bone_edit',120))
    def long_call(mode):
        driver=d['volatile'] if mode=='revoke' else d['writer']
        observed=run.acquire(driver,ttl=120 if mode=='revoke' else (2 if mode=='renew' else 1))
        render=run.async_call(driver,'render_scene_image',{'engine':args.long_engine,'samples':args.samples,'width':args.long_render_size,'height':args.long_render_size})
        status=common.wait_for(lambda:(lambda value:value if value.get('inflight',0)>0 else None)(unpack(d['rival'].call('write_lease_status'))),timeout=8,label='actual typed render inflight')
        fast=[];start=time.monotonic();raw=None
        if mode=='renew':
            while time.monotonic()-start<1.3:
                before=time.monotonic();renew=unpack(driver.call('write_lease_renew',{'ttl_seconds':10}));fast.append(time.monotonic()-before)
                assert renew['lease_id']==status['lease_id'] and fast[-1]<1.0
                time.sleep(0.15)
        elif mode=='release':unpack(driver.call('write_lease_release'))
        elif mode=='revoke':
            # First preserve the original public running call_id while credential
            # is valid. Revocation itself is the explicitly approved pure CPU
            # trusted fixture component seam, not UI/RPC revocation evidence.
            raw=render.result(timeout=8)
            result,_=f.action('revoke_volatile');assert result.get('source')=='trusted-local pure-CPU component fixture',result
        else:time.sleep(1.15)
        current=unpack(d['rival'].call('write_lease_status'))
        assert current.get('inflight',0)>0,'Render ended before required overlap; native evidence inconclusive'
        assert current['lease_id']==status['lease_id']
        if mode!='renew':assert current['state']=='draining',current
        competitor=run.async_call(d['rival'],'write_lease_acquire',{'scene_id':observed['scene_id'],'expected_revision':observed['revision']})
        # Acquire is a genuine main-thread queued operation. Never require an
        # instantaneous reply while actual render owns that main thread.
        still=unpack(d['admin'].call('write_lease_status'))
        assert still.get('inflight',0)>0 and still['lease_id']==status['lease_id'],still
        if raw is None:raw=render.result(timeout=8)
        payload=(raw.get('result') or {}).get('structuredContent') or {};call_id=payload.get('call_id')
        assert call_id and payload.get('status')=='running',raw
        code,forbidden=d['reader'].request('GET','/calls/'+call_id);assert code==404,forbidden
        if mode=='revoke':
            code,denied=driver.request('GET','/calls/'+call_id);assert code==403,denied
        def terminal():
            code,value=d['admin'].request('GET','/calls/'+call_id);assert code==404,value
            if mode=='revoke':
                lease=unpack(d['admin'].call('write_lease_status'))
                return {'status':'unobservable_after_revocation','drain_finished':True} if lease.get('lease_id')!=status['lease_id'] or lease['state']=='free' else None
            _,value=driver.request('GET','/calls/'+call_id)
            return value if value.get('status') in {'succeeded','failed','cancelled'} else None
        outcome=common.wait_for(terminal,timeout=180,label='owned typed render terminal/drain')
        if mode!='revoke':assert outcome['status']=='succeeded',outcome
        competition=competitor.result(timeout=8)
        # Any successful handoff is inspected only AFTER trusted finish/drain.
        # Terminal outcome and call ownership above are not inferred from shutdown.
        return {'mode':mode,'actual_inflight':True,'original_lease_held_during_busy_probe':True,'fast_renew_seconds':fast,
                'terminal':run.audit.public_result(outcome,'terminal public evidence'),'competitor_response_after_drain':competition,'revoked_outcome_not_claimed_completed':mode=='revoke'}
    for mode in ('renew','expiry','release','revoke'):
        run.scenario('actual-render-inflight-'+mode,lambda mode=mode:long_call(mode))
    def viewport():
        run.acquire(d['writer']);before=unpack(d['writer'].call('viewport_state'));outcomes=[];png_proofs=[]
        for view in ('camera','current'):
            raw=d['writer'].call('render_viewport',{'view':view,'quality':'fast','width':256,'height':256})
            images=[item for item in (raw.get('result') or {}).get('content',[]) if item.get('type')=='image']
            evidence={'view':view,'requested_dimensions':[256,256],'image_count':len(images),'images':[]}
            for image in images:
                try:
                    decoded=base64.b64decode(image.get('data',''),validate=True)
                    info={'decode_valid':True,**inspect_png_header(decoded)}
                except (ValueError,TypeError) as exc:
                    info={'decode_valid':False,'decode_error_type':type(exc).__name__}
                evidence['images'].append(info)
            # Persist only safe image dimensions/hashes/header flags before assertions.
            # The HTTP recorder has already compacted the original public response.
            run.report.setdefault('gui_fast_png_evidence',[]).append(evidence);run.audit.save()
            data=unpack(raw)
            assert data.get('render_mode')=='opengl',data
            assert len(images)==1,evidence
            info=require_requested_png(evidence['images'][0])
            path=Path(data['path']).resolve();assert path.is_relative_to(run.work),data
            info['file_sha256']=hashlib.sha256(path.read_bytes()).hexdigest();run.audit.save()
            assert info['file_sha256']==info['sha256'],info
            assert data.get('size_bytes')==info['size_bytes'] and [data.get('width'),data.get('height')]==[256,256],data
            outcomes.append(data);png_proofs.append(evidence)
        after=unpack(d['writer'].call('viewport_state'));assert before==after,{'before':before,'after':after}
        return {'actual_GUI_fast_views':['camera','current'],'viewport_state_restored':True,'outputs':outcomes,'PNG_proofs':png_proofs}
    run.scenario('actual-GUI-fast-viewport-state',viewport)
    def late_timer():
        run.acquire(d['writer']);unpack(d['writer'].call('place_camera',{'name':'S3Camera','location':[7,-8,6]}))
        _,identifier=f.action('late_timer');target=f.base/'responses'/(identifier+'.timer.json')
        common.wait_for(target.exists,timeout=5,label='actual late Blender timer callback')
        expect_error(d['writer'].call('place_camera',{'name':'S3DeniedCamera'}),'STALE_OBSERVATION')
        return {'actual_timer':json.loads(target.read_text()),'late_event_conflicted':True}
    run.scenario('actual-late-Blender-timer-conflict',late_timer)
    def private_s2():
        assert unpack(d['rival'].call('write_lease_status'))['state']=='free'
        children=[]
        for index in range(2):
            slot=unpack(s['writer'].call('slot_open',{'source':'live','gui':False,'label':'s3-private-'+str(index),'ttl_minutes':10,'operation_key':'s3-open-'+str(index)}))['slot']
            def ready():
                slots=unpack(d['writer'].call('slot_list',{'limit':20}))['slots']
                return next((item for item in slots if item['slot_id']==slot['slot_id'] and item['state']=='ready'),None)
            slot=common.wait_for(ready,timeout=120,label='own delegated child ready')
            credential=d['writer'].children[slot['instance_id']];path=run.base/('child-'+str(index)+'.credential.json')
            descriptor=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(descriptor,'w',encoding='utf-8') as handle:json.dump(credential,handle)
            env=dict(run.env);env['BLENDER_AI_BRIDGE_CREDENTIAL_FILE']=str(path)
            proxy=Mcp(run.package,args.python,slot['instance_id'],env,'child-'+str(index)+'-stdio',run.audit);run.proxies.append(proxy)
            child=Http(credential,'child-'+str(index)+'-http',run.audit);children.append((slot,proxy,child))
            unpack(proxy.call('slot_transform',{'object_name':'S2Cube','location':[3.25,0,0.1+index*0.1]}))
            expect_error(child.call('write_lease_acquire',{}),'CREDENTIAL_SCOPE_FORBIDDEN','ROLE_FORBIDDEN')
            expect_error(child.call('execute_bpy_script',{'code':'result = 1','read_only':True}),'ROLE_FORBIDDEN','CREDENTIAL_SCOPE_FORBIDDEN')
        first=unpack(children[0][1].call('render_views',common.render_spec('s3-child-render',views=16)))['job']
        def activated():
            with run.scheduler._lock():records=list(run.scheduler._read()['records'].values())
            return next((item for item in records if item['identity']['task_id']==first['job_id'] and item['state']=='running'),None)
        common.wait_for(activated,timeout=90,label='actual child activation')
        queued=unpack(children[1][1].call('render_views',common.render_spec('s3-own-cancel')))['job']
        second_render_directory=run.base/'slot-data/work'/children[1][0]['slot_id']/('render-'+queued['job_id'])
        def cancellation_evidence(job,terminal=False):
            with run.scheduler._lock():
                records=list(run.scheduler._read()['records'].values())
                receipts=[run.scheduler._receipt(path.stem) for path in sorted((run.work/'shared-gpu/archive').glob('*.json'))]
            receipts=[item for item in receipts if item and item.get('identity',{}).get('task_id')==queued['job_id']]
            return assert_same_family_cancel(job,queued['job_id'],records,receipts,first_id=first['job_id'],
                                             terminal=terminal,render_directory_exists=second_render_directory.exists())
        # Both children belong to ONE family. Its non-head stays local FIFO queued
        # before shared.enqueue; requiring a global queued record would be wrong.
        local_queued=unpack(children[1][1].call('slot_job_status',{'job_id':queued['job_id']}))['job']
        queued_evidence=cancellation_evidence(local_queued)
        run.report['s2_same_family_before_cancel']=queued_evidence;run.audit.save()
        expect_error(d['rival'].call('slot_close',{'slot_id':children[0][0]['slot_id'],'operation_key':'s3-forged-close'}),'SLOT_OWNER_MISMATCH')
        cancellation=unpack(children[1][1].call('slot_job_cancel',{'job_id':queued['job_id']}))
        assert cancellation['job']['state'] in {'cancelling','cancelled'} and cancellation['job']['cancel_requested'],cancellation
        def terminal(child,job):
            value=unpack(child.call('slot_job_status',{'job_id':job['job_id']}))['job']
            return value if value['state'] in {'completed','cancelled','crashed','failed'} else None
        second=common.wait_for(lambda:terminal(children[1][1],queued),timeout=60,label='own cancel terminal')
        cancelled_evidence=cancellation_evidence(second,terminal=True)
        run.report['s2_same_family_cancelled']=cancelled_evidence;run.audit.save()
        completed=common.wait_for(lambda:terminal(children[0][1],first),timeout=240,label='own private render terminal');assert completed['state']=='completed',completed
        images=common.verify_images(completed,run.work)
        f.action('settle')  # Give the original family head's completion normal event-loop ticks.
        second_after=unpack(children[1][1].call('slot_job_status',{'job_id':queued['job_id']}))['job']
        after_first_evidence=cancellation_evidence(second_after,terminal=True)
        assert not any(item['identity']['task_id']==queued['job_id'] and item['state'] in {'offered','running','cancel_requested'}
                       for sample in run.samples for item in sample['records']),'Cancelled job activated in sampled history'
        run.report['s2_same_family_after_first_completed']=after_first_evidence;run.audit.save()
        unpack(children[1][1].call('slot_job_cleanup',{'job_id':queued['job_id']}))
        output=run.base/'private-publication.blend';publication=unpack(children[0][1].call('slot_publish',{'output_path':str(output),'operation_key':'s3-publish','objects':['S2Cube']}))
        assert output.is_file() and hashlib.sha256(output.read_bytes()).hexdigest()==publication['sha256']
        unpack(s['writer'].call('slot_close',{'slot_id':children[1][0]['slot_id'],'operation_key':'s3-close-cleanup','cleanup':True}))
        delegated=unpack(s['delegator'].call('slot_open',{'source':'live','gui':False,'label':'s3-revoke-child','operation_key':'s3-delegator-open'}))['slot']
        def delegated_ready():
            records=unpack(d['delegator'].call('slot_list',{'limit':20}))['slots']
            return next((item for item in records if item['slot_id']==delegated['slot_id'] and item['state']=='ready'),None)
        delegated=common.wait_for(delegated_ready,timeout=120,label='separate revocation child ready')
        scoped=Http(d['delegator'].children[delegated['instance_id']],'revocation-child-http',run.audit)
        unpack(scoped.call('scene_overview'));f.action('revoke_delegator')
        expect_error(scoped.call('scene_overview'),'CREDENTIAL_REVOKED')
        stopped_control,_=f.action('stop_parent_control');assert stopped_control['control_thread_stopped']
        assert d['reader'].request('GET','/health')[0]==200
        expect_error(children[0][2].call('scene_overview'),'CREDENTIAL_PARENT_UNREACHABLE','CREDENTIAL_REVOKED')
        return {'independent_master_lease':True,'explicit_child_proxy':True,'verified_images':images,'own_cancel':second_after['state'],'same_family_queued':queued_evidence,'cancelled_before_first_finish':cancelled_evidence,'cancelled_after_first_finish':after_first_evidence,'publication':publication,'parent_unreachable_denied':True,'separate_child_scope_revocation_denied':True}
    run.scenario('private-S2-scoped-delegation-and-parent-unreachable',private_s2)


def selfcheck(temp_root):
    assert GUI_FLAGS==['--factory-startup','--disable-autoexec','--python-exit-code','1']
    def png_header(width,height):
        chunk=b'IHDR'+struct.pack('>II',width,height)+bytes((8,6,0,0,0))
        return b'\x89PNG\r\n\x1a\n'+struct.pack('>I',13)+chunk+struct.pack('>I',zlib.crc32(chunk)&0xffffffff)
    valid=png_header(256,256);proof=require_requested_png(inspect_png_header(valid))
    assert proof['sha256']==hashlib.sha256(valid).hexdigest()
    for invalid in (png_header(1920,1080),b'not PNG',b'not PNG!'+valid[8:],valid[:12]+b'IDAT'+valid[16:],valid[:-1]+bytes([valid[-1]^1])):
        try:require_requested_png(inspect_png_header(invalid))
        except AssertionError:pass
        else:raise AssertionError('Fast viewport PNG selfcheck accepted wrong dimensions/invalid header or CRC')
    first={'identity':{'task_id':'first'},'state':'running'}
    queued={'job_id':'second','state':'queued','started_at':None,'progress':None,'result':None}
    assert_same_family_cancel(queued,'second',[first],first_id='first')
    cancelled={**queued,'state':'cancelled','cancel_requested':True}
    receipt={'identity':{'task_id':'second'},'state':'cancelled'}
    assert_same_family_cancel(cancelled,'second',[],[receipt],terminal=True)
    # A terminal global cancellation record/receipt is harmless, not an execution.
    assert_same_family_cancel(cancelled,'second',[receipt],[receipt],terminal=True)
    invalid=[]
    for mutation in ({'job_id':'wrong-job'},{'state':'running'},{'started_at':0},
                     {'progress':{'view':1}},{'result':{'artifacts':[]}}):
        invalid.append(({**queued,**mutation},[first],{},False))
    for state in ('offered','running','cancel_requested'):
        invalid.append((queued,[first,{'identity':{'task_id':'second'},'state':state}],{},False))
    invalid.append((queued,[{'identity':{'task_id':'wrong-first'},'state':'running'}],{},False))
    invalid.append((cancelled,[{'identity':{'task_id':'second'},'state':'queued'}],{'terminal':True},False))
    invalid.append((cancelled,[],{'terminal':True,'receipts':[{'identity':{'task_id':'wrong-job'},'state':'cancelled'}]},False))
    invalid.append((cancelled,[],{'terminal':True},True))
    for job,records,options,artifacts in invalid:
        try:assert_same_family_cancel(job,'second',records,first_id='first',render_directory_exists=artifacts,**options)
        except AssertionError:pass
        else:raise AssertionError('Same-family queue selfcheck accepted execution/wrong identity/latent work')
    with tempfile.TemporaryDirectory(prefix='s3-author-selfcheck-',dir=temp_root) as temporary:
        root=Path(temporary).resolve();assert root.parent==temp_root and root.name.startswith('s3-author-selfcheck-')
        base=root/'master';base.mkdir()
        with patch.dict(os.environ,{'BLENDER_AI_BRIDGE_CREDENTIAL_FILE':'NEVER_READ_NORMAL_PROFILE','BLENDER_AI_BRIDGE_INSTANCE_ID':'NEVER_SELECT'},clear=False):
            env=common.make_env(base,root/'shared',root/'discovery','http://127.0.0.1:1')
        profiles=('BLENDER_USER_CONFIG','BLENDER_USER_SCRIPTS','BLENDER_USER_DATAFILES','BLENDER_USER_EXTENSIONS','APPDATA','LOCALAPPDATA','USERPROFILE')
        assert len({env[key] for key in profiles})==7 and all(Path(env[key]).is_dir() for key in profiles)
        assert env['TEMP']==env['TMP']==env['TMPDIR']==str(base/'tmp')
        assert 'BLENDER_AI_BRIDGE_CREDENTIAL_FILE' not in env and 'BLENDER_AI_BRIDGE_INSTANCE_ID' not in env
        report={'status':'failed','native_run':False,'calls':[],'cleanup':[],'cleanup_errors':[],'package_before':{}}
        audit=Audit(root/'report.json',report);audit.register_secret('secret-only-for-selfcheck')
        try:audit.check_public({'leak':'secret-only-for-selfcheck'},'CPU leak injection')
        except AssertionError:pass
        else:raise AssertionError('Secret scanner did not reject leak')
        audit.record({'agent':'cpu','method':'tools/call','request_id':1,'tool':'scene_overview','phase':'sent'})
        audit.record({'agent':'cpu','method':'tools/call','request_id':1,'tool':'scene_overview','phase':'response','response':{'result':{}}})
        assert report['mcp_counts']['tool_calls']==1 and report['mcp_counts']['responses']==1
        run=Run(root,root/'unused',root/'package',audit)
        bad=Mock();bad.agent='injected';bad.close.side_effect=RuntimeError('injected proxy close')
        good=Mock();good.agent='survivor';good.close.return_value={'confirmed_exit':True,'reader_stopped':True}
        run.proxies=[good,bad]
        fixture=Mock(paths=[],post_attempts=[]);fixture.close.side_effect=RuntimeError('injected fixture close');fixture.thread.is_alive.return_value=False;run.fixture_server=fixture
        logfile=Mock();run.log=logfile
        retained=Mock(pid=90001,returncode=0);retained.wait.return_value=0;retained.poll.return_value=0
        run.host=retained;run.base=base
        with patch.object(common,'manifest',return_value={}):
            try:
                try:raise ValueError('primary-setup-failure')
                finally:run.cleanup()
            except ValueError as exc:assert str(exc)=='primary-setup-failure'
        good.close.assert_called_once();bad.close.assert_called_once();fixture.close.assert_called_once();logfile.close.assert_called_once()
        retained.wait.assert_called_once();retained.terminate.assert_not_called();retained.kill.assert_not_called()
        assert report['monitor_stopped'] and (root/'report.json').is_file() and len(report['cleanup_errors'])==2
    print('S3_AUTHOR_SELFCHECK_PASS: external Python only; PNG 256x256/SHA/header+CRC and wrong-size rejection, same-family local FIFO/cancel receipt/12 negative states, fresh aliases/selectors, safe audit, retained ownership, primary failure/finally; native UNRUN')
    return 0


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    source=parser.add_mutually_exclusive_group();source.add_argument('--zip',type=Path);source.add_argument('--addon-root',type=Path)
    parser.add_argument('--blender',type=Path,default=Path(r'C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe'))
    parser.add_argument('--python',default=sys.executable);parser.add_argument('--expected-version');parser.add_argument('--expected-zip-sha256')
    parser.add_argument('--temp-root',type=Path)
    parser.add_argument('--output-root',type=Path)
    parser.add_argument('--selfcheck',action='store_true');parser.add_argument('--prepare-only',action='store_true');parser.add_argument('--allow-native-gpu-window',action='store_true')
    parser.add_argument('--long-render-size',type=int,default=1024);parser.add_argument('--samples',type=int,default=128)
    parser.add_argument('--long-engine',choices=('CYCLES','BLENDER_EEVEE'),default='CYCLES')
    args=parser.parse_args()
    if args.temp_root is None or not args.temp_root.is_absolute():parser.error('--temp-root must be an explicit absolute directory')
    if args.output_root is not None and not args.output_root.is_absolute():parser.error('--output-root must be absolute')
    common.native_parent_identity(args.temp_root)
    if args.selfcheck:return selfcheck(args.temp_root)
    if not (args.zip or args.addon_root):parser.error('Choose --zip or --addon-root')
    if not args.prepare_only and not (args.allow_native_gpu_window and args.zip and args.expected_version and args.expected_zip_sha256):parser.error('Native needs explicit root grant + frozen ZIP/version/SHA flags')
    assert 256<=args.long_render_size<=4096 and 1<=args.samples<=4096
    identifier=time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:10]
    if args.output_root is not None:
        root=args.output_root.absolute();identifier=root.name;common.create_native_output(root)
    else:
        root=ARTIFACTS/identifier;root.parent.mkdir(parents=True,exist_ok=True);common.create_native_output(root)
    work=args.temp_root/('s3-native-'+identifier)
    report={'status':'preparing','native_run':False,'runtime_qualified':False,'runner_pid':os.getpid(),'run_id':identifier,
            'temp_root':str(args.temp_root),'artifact_root':str(root),'calls':[],'scenarios':[],'cleanup':[],'cleanup_errors':[],
            'scope':'disposable minimized GUI master + factory headless own children; normal profile untouched',
            'PNG_evidence_limit':'signature/dimensions/SHA only; no visual-quality acceptance','work_root':str(work),
            'fixture_seams':['real GUI timer wraps unchanged product dispatch with bounded queue pause',
                             'known volatile principal pure-CPU local revocation component integration; not UI/RPC revocation']}
    audit=Audit(root/'report.json',report);run=None
    try:
        audit.save();package,version,digest=common.prepare_package(args,root)
        report.update(package=str(package),version=version,zip_sha256=digest,package_before=common.manifest(package),status='prepared');audit.save()
        if args.prepare_only:print(json.dumps({'report':str(audit.path),'status':'prepared','native_run':False,'runtime_qualified':False}));return 0
        report.update(native_run=True,status='running');run=Run(root,work,package,audit);run.launch(args);native_scenarios(run,args)
        report['status']='passed' if report['scenarios'] and all(row['status']=='passed' for row in report['scenarios']) else 'failed'
    except BaseException as exc:
        report.update(status='failed',error=type(exc).__name__+': '+str(exc));raise
    finally:
        if run is not None:run.cleanup()
        else:audit.save()
    print(json.dumps({'report':str(audit.path),'status':report['status'],'work_root':str(work)}));return 0 if report['status']=='passed' else 1


if __name__=='__main__':raise SystemExit(main())
