"""Public conformance harness contracts, fake transport only; no Blender/Popen/network."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
def module():
    spec=importlib.util.spec_from_file_location('conformance_fixture',ROOT/'tests/contract_conformance.py')
    value=importlib.util.module_from_spec(spec);spec.loader.exec_module(value);return value

class Passes:
    def __init__(self,events):self.events=events;self.counter=0
    def wait_next(self):
        self.counter+=1;self.events.append(('pass',self.counter));return {'host_epoch':'host','instance_id':'instance','pid':1,'counter':self.counter}

class Transport:
    def __init__(self,replies=None):
        self.replies=replies or {};self.lease_context={};self.active=None;self.events=[];self.calls=[];self.serial=0
        self.context={'host_epoch':'host','document_epoch':'doc','scene_id':'scene','revision':'revision'}
    def forward(self,request):
        name=request['params'].get('name');arguments=request['params'].get('arguments') or {};self.calls.append((name,arguments));self.events.append(('rpc',name))
        def public(value):return {'structuredContent':value,'content':[],'isError':False}
        if name=='write_lease_status':return public(self.active or {'state':'free'})
        if name=='write_lease_release':self.active=None;self.lease_context={};return public({'state':'free'})
        if name=='observe_write_context':return public(dict(self.context))
        if name=='write_lease_acquire':
            self.serial+=1;self.active={**self.context,'lease_id':'lease-'+str(self.serial),'principal_id':'principal','state':'active','inflight':0}
            self.lease_context={'lease_token':'PRIVATE_SECRET'}
            return public(dict(self.active))
        reply=self.replies.get(name)
        if callable(reply):reply=reply(arguments)
        if reply is None:reply=public({'success':True})
        if reply.get('isError'):self.active=None
        return reply

class Phases(unittest.TestCase):
    def setUp(self):self.m=module()
    def arrange(self,replies=None):
        transport=Transport(replies);self.m._TRANSPORT=transport;self.m._TRACE=[]
        phases=self.m.FixtureLeases(Passes(transport.events));self.m._FIXTURE_PHASES=phases
        return transport,phases
    def test_expected_writer_errors_have_separate_one_shot_leases_and_no_stale_retry(self):
        error={'isError':True,'structuredContent':{'status':'error','errors':[{'code':'STALE_OBSERVATION','reason':'original first reason'}]},'content':[]}
        transport,phases=self.arrange({'observe_scene':error,'crop_observation':error})
        first=phases.call(None,None,'observe_scene',{'id':'one'},1)
        second=phases.call(None,None,'crop_observation',{'id':'two'},2)
        self.assertTrue(first['isError']);self.assertTrue(second['isError'])
        self.assertEqual([name for name,_ in transport.calls].count('observe_scene'),1)
        self.assertEqual([name for name,_ in transport.calls].count('crop_observation'),1)
        self.assertEqual([name for name,_ in transport.calls].count('write_lease_acquire'),2)
        self.assertEqual(transport.serial,2)
        first_record=next(row for row in self.m._TRACE if row.get('tool')=='observe_scene')
        self.assertEqual(first_record['response']['structuredContent']['errors'][0]['reason'],'original first reason')
        for index,event in enumerate(transport.events):
            if event==('rpc','observe_write_context'):self.assertEqual(transport.events[index-1][0],'pass')
    def test_safe_original_trace_has_no_private_or_encoded_image_data(self):
        result={'isError':True,'structuredContent':{'errors':[{'code':'ERROR','reason':'original'}],'credential':'SECRET','_meta':{'bad':1},'_bridge_private':{'lease_token':'SECRET'}},
                'content':[{'type':'image','mimeType':'image/png','data':'IMAGE_BASE64_SECRET'},{'type':'text','text':'SECRET'}]}
        transport,phases=self.arrange({'observe_scene':result});phases.call(None,None,'observe_scene',{},1)
        output=json.dumps(self.m.safe_public(self.m._TRACE))
        for forbidden in ('PRIVATE_SECRET','IMAGE_BASE64_SECRET','"credential"','"lease_token"','"_meta"','"_bridge_private"','"acquire_nonce"'):self.assertNotIn(forbidden,output)
        record=next(row for row in self.m.safe_public(self.m._TRACE) if row.get('tool')=='observe_scene')
        self.assertEqual(record['response']['content'][0]['encoded_length'],len('IMAGE_BASE64_SECRET'))
        self.assertEqual(record['response']['structuredContent']['errors'][0]['reason'],'original')
    def test_foreign_or_inflight_lease_never_released(self):
        transport,phases=self.arrange();transport.active={'state':'active','principal_id':'foreign','lease_id':'foreign','inflight':0}
        with self.assertRaisesRegex(self.m.FixtureBlocked,'foreign'):phases.begin()
        self.assertNotIn('write_lease_release',[name for name,_ in transport.calls])
        for state in ('active','draining'):
            transport.active={'state':state,'inflight':1}
            with self.assertRaisesRegex(self.m.FixtureBlocked,'inflight'):phases.begin()
            self.assertNotIn('write_lease_release',[name for name,_ in transport.calls])
    def test_initial_error_recorded_and_none_dependencies_blocked_in_public_main(self):
        error={'isError':True,'structuredContent':{'status':'error','errors':[{'code':'STALE_OBSERVATION','reason':'PRIMARY-EXACT'}]},'content':[]}
        transport=Transport({'observe_scene':error,'get_capabilities':{'isError':False,'structuredContent':{'data':{'session':{'session_id':'conformance'},'channels':[],'modes':[],'delivery':{},'coordinates':{},'limits':{}}},'content':[]}})
        original=transport.forward
        schemas=self.m._load('portable_schema',ROOT/'addon/blender_ai_bridge/tools/contract_schemas.py').SCHEMAS
        def forward(request):
            if request['method']=='tools/list':return {'tools':[{'name':name,'inputSchema':value} for name,value in schemas.items()]}
            return original(request)
        transport.forward=forward
        with tempfile.TemporaryDirectory(dir=r'F:\Temp') as directory:
            credential=Path(directory)/'credential.json';credential.write_text(json.dumps({'instance_id':'instance','host_epoch':'host','credential':'NOT_LOGGED','port':1}))
            report_file=Path(directory)/'checkpoint-report.json'
            proxy=type('Proxy',(),{'Stdio':lambda **kwargs:transport})
            output=io.StringIO()
            with patch.object(self.m,'_load',return_value=proxy),patch.object(self.m,'FixturePassBarrier',return_value=Passes(transport.events)),patch.object(self.m,'authenticated_host_identity',return_value={'host_epoch':'host','instance_id':'instance','pid':1}),contextlib.redirect_stdout(output):
                code=self.m.main(['--credential-file',str(credential),'--fixture-pass-file',str(Path(directory)/'pass.json'),'--report-file',str(report_file)])
            durable=json.loads(report_file.read_text(encoding='utf-8'))
        self.assertEqual(code,1);self.assertIn('PRIMARY-EXACT',output.getvalue());self.assertIn('blocked_reason',output.getvalue())
        self.assertTrue(durable['report_complete']);self.assertFalse(durable['ok'])
        self.assertIn('PRIMARY-EXACT',durable['primary_observation_response']['structuredContent']['errors'][0]['reason'])
        for name,_ in transport.calls:self.assertNotIn(name,('crop_observation','pick_surface','inspect_object','compare_observations','analyze_reference'))
        self.assertIn('"registry_pointers": false',output.getvalue())
        self.assertNotIn('NOT_LOGGED',output.getvalue());self.assertNotIn('PRIVATE_SECRET',output.getvalue())

    def test_unexpected_target_change_never_mints_another_lease(self):
        transport,phases=self.arrange();phases.call(None,None,'scene_overview',{},1)
        transport.context['scene_id']='different-scene'
        with self.assertRaisesRegex(self.m.FixtureBlocked,'target/document change'):phases.call(None,None,'scene_overview',{},2)
        self.assertEqual(transport.serial,1)
        self.assertEqual([name for name,_ in transport.calls].count('scene_overview'),1)

    def test_changed_after_settle_acquire_is_not_retried(self):
        transport,phases=self.arrange();original=transport.forward
        def forward(request):
            if request['params'].get('name')=='write_lease_acquire':
                transport.calls.append(('write_lease_acquire',request['params']['arguments']))
                return {'isError':True,'structuredContent':{'status':'error','errors':[{'code':'STALE_OBSERVATION'}]},'content':[]}
            return original(request)
        transport.forward=forward
        with self.assertRaisesRegex(self.m.FixtureBlocked,'control refused'):
            phases.call(None,None,'observe_scene',{},1)
        names=[name for name,_ in transport.calls]
        self.assertEqual(names.count('write_lease_acquire'),1);self.assertNotIn('observe_scene',names)
    def test_happy_fixture_preserves_all_sixteen_checks_and_old_observation_after_move(self):
        transport=Transport();observation_count=[0]
        def response(code=None,data=None,images=False):
            return {'isError':code is not None,'structuredContent':{'status':'error' if code else 'complete','data':data or {},'errors':[{'code':code}] if code else []},
                    'content':[{'type':'image','mimeType':'image/png','data':'NOT_PUBLISHED_BASE64'}] if images else []}
        def observe(arguments):
            if arguments.get('session_id')=='missing-session':return response('SESSION_NOT_FOUND')
            observation_count[0]+=1;return response(data={'observation_id':'obs-'+str(observation_count[0])},images=True)
        transport.replies={
            'get_capabilities':lambda args:response(data={'session':{'session_id':'conformance'},'channels':[],'modes':[],'delivery':{},'coordinates':{},'limits':{}}) if args else response('INVALID_INPUT'),
            'observe_scene':observe,'crop_observation':response('OUT_OF_BOUNDS'),'pick_surface':lambda args:response('OUT_OF_BOUNDS' if args['pixel']['x']==320 else 'STALE_OBSERVATION'),
            'inspect_object':response('OBJECT_NOT_FOUND'),'compare_observations':response('INCOMPARABLE_OBSERVATIONS'),
            'analyze_reference':lambda args:response('ARTIFACT_UNAVAILABLE' if args['image_artifact_id']=='artifact-doesnotexist-source' else 'MODEL_UNAVAILABLE')}
        original=transport.forward
        schemas=self.m._load('happy_schema',ROOT/'addon/blender_ai_bridge/tools/contract_schemas.py').SCHEMAS
        def forward(request):
            if request['method']=='tools/list':return {'tools':[{'name':name,'inputSchema':value} for name,value in schemas.items()]}
            return original(request)
        transport.forward=forward
        with tempfile.TemporaryDirectory(dir=r'F:\Temp') as directory:
            credential=Path(directory)/'credential.json';credential.write_text(json.dumps({'instance_id':'instance','host_epoch':'host','credential':'NEVER_LOGGED','port':1}))
            report_file=Path(directory)/'complete-report.json'
            proxy=type('Proxy',(),{'Stdio':lambda **kwargs:transport});output=io.StringIO()
            with patch.object(self.m,'_load',return_value=proxy),patch.object(self.m,'FixturePassBarrier',return_value=Passes(transport.events)),patch.object(self.m,'authenticated_host_identity',return_value={'host_epoch':'host','instance_id':'instance','pid':1}), \
                 patch.object(self.m,'registry_errors',return_value=[]),contextlib.redirect_stdout(output):
                code=self.m.main(['--credential-file',str(credential),'--fixture-pass-file',str(Path(directory)/'pass.json'),'--report-file',str(report_file)])
            durable=json.loads(report_file.read_text(encoding='utf-8'))
        report=json.JSONDecoder().raw_decode(output.getvalue())[0]
        self.assertEqual(code,0);self.assertEqual(len(report['checks']),16);self.assertTrue(all(report['checks'].values()))
        self.assertTrue(durable['report_complete']);self.assertTrue(durable['ok']);self.assertEqual(len(durable['checks']),16)
        self.assertGreater([name for name,_ in transport.calls].count('write_lease_release'),0)
        self.assertEqual(report['contract_tools'],12);self.assertEqual(report['live_contract_tool_count'],7);self.assertEqual(len(report['live_unexercised_tool_names']),5)
        self.assertEqual(transport.serial,14)
        last_pick=[args for name,args in transport.calls if name=='pick_surface'][-1]
        self.assertEqual(last_pick['observation']['observation_id'],'obs-1');self.assertTrue(report['fixture_move_success'])
        for secret in ('PRIVATE_SECRET','NEVER_LOGGED','NOT_PUBLISHED_BASE64'):self.assertNotIn(secret,output.getvalue())

class Marker(unittest.TestCase):
    def test_actual_counter_advance_identity_atomic_replacement_and_deadline(self):
        m=module()
        with tempfile.TemporaryDirectory(dir=r'F:\Temp') as directory:
            path=Path(directory)/'fixture-pass.json';now=[0.];value={'host_epoch':'host','instance_id':'instance','pid':7,'counter':0,'stopped':False}
            def write():
                temporary=path.with_suffix('.writing');temporary.write_text(json.dumps(value));temporary.replace(path)
            write()
            def sleeper(delay):now[0]+=delay;value['counter']+=1;write()
            barrier=m.FixturePassBarrier(path,{'host_epoch':'host','instance_id':'instance','pid':7},clock=lambda:now[0],sleeper=sleeper)
            self.assertEqual(barrier.wait_next()['counter'],1)
            value['host_epoch']='wrong';write()
            with self.assertRaisesRegex(m.FixtureBlocked,'wrong host'):barrier.wait_next()
            value['host_epoch']='host';value['counter']=0;write()
            with self.assertRaisesRegex(m.FixtureBlocked,'regressed'):barrier.wait_next()
            value['counter']=2;value['pid']=8;write()
            with self.assertRaisesRegex(m.FixtureBlocked,'wrong host|PID identity'):barrier.wait_next()
            value['pid']=7;value['stopped']=True;write()
            with self.assertRaisesRegex(m.FixtureBlocked,'stopped'):barrier.wait_next()
            value['stopped']=False;write()
            stalled=m.FixturePassBarrier(path,{'host_epoch':'host','instance_id':'instance','pid':7},clock=lambda:now[0],sleeper=lambda delay:now.__setitem__(0,now[0]+delay),timeout=.03,max_attempts=3)
            with self.assertRaisesRegex(m.FixtureBlocked,'deadline'):stalled.wait_next()

    def test_parent_replacement_and_authenticated_health_identity_are_checked(self):
        m=module()
        with tempfile.TemporaryDirectory(dir=r'F:\Temp') as directory:
            root=Path(directory).resolve();parent=root/'owned';parent.mkdir();path=parent/'fixture-pass.json'
            value={'host_epoch':'host','instance_id':'instance','pid':7,'counter':0,'stopped':False};path.write_text(json.dumps(value))
            barrier=m.FixturePassBarrier(path,{'host_epoch':'host','instance_id':'instance','pid':7})
            replacement=root/'retired';self.assertEqual(parent.resolve().parent,root);self.assertEqual(replacement.parent,root)
            parent.rename(replacement);parent.mkdir();path.write_text(json.dumps(value))
            with self.assertRaisesRegex(m.FixtureBlocked,'replaced'):barrier.read()
        credential={'host_epoch':'host','instance_id':'instance','port':1234}
        transport=type('Transport',(),{'record_or_discover':lambda self:{'private':'not serialized'},'_identity_headers':lambda self:{'private':'not serialized'}})()
        health={**credential,'pid':7};proxy=type('Proxy',(),{'local_request':lambda *args,**kwargs:(200,json.dumps(health).encode())})
        self.assertEqual(m.authenticated_host_identity(proxy,transport,credential)['pid'],7)
        health['instance_id']='wrong'
        with self.assertRaisesRegex(m.FixtureBlocked,'target changed'):m.authenticated_host_identity(proxy,transport,credential)

class ReportIO(unittest.TestCase):
    def setUp(self):self.m=module()
    def test_atomic_incomplete_checkpoint_is_utf8_safe_public_and_never_ok(self):
        m=self.m
        with tempfile.TemporaryDirectory(dir=r'F:\Temp') as directory:
            path=Path(directory)/'report.json';m._REPORT_FILE=path
            m._REPORT_STATE={'ok':True,'text':'Запрос → отклонён','credential':'SECRET','_meta':{'secret':1},
                             '_bridge_private':{'lease_token':'PRIVATE_SECRET'},'acquire_nonce':'NONCE',
                             'image':{'type':'image','mimeType':'image/png','data':'BASE64_PRIVATE'}}
            m._write_report_checkpoint()
            report=json.loads(path.read_text(encoding='utf-8'))
            self.assertFalse(report['report_complete']);self.assertFalse(report['ok'])
            self.assertEqual(report['text'],'Запрос → отклонён')
            serialized=json.dumps(report)
            for secret in ('SECRET','PRIVATE_SECRET','NONCE','BASE64_PRIVATE','"_meta"','"_bridge_private"','"acquire_nonce"'):
                self.assertNotIn(secret,serialized)
            self.assertEqual(report['image']['encoded_length'],len('BASE64_PRIVATE'))
            self.assertEqual(list(Path(directory).glob('*.tmp')),[])

    def test_rpc_checkpoint_survives_later_domain_failure(self):
        m=self.m;transport=Transport({'observe_scene':{'isError':True,'structuredContent':{'errors':[{'code':'STALE_OBSERVATION','reason':'original → reason'}]},'content':[]}})
        m._TRANSPORT=transport;m._TRACE=[];m._REPORT_STATE={'ok':True,'public_responses':m._TRACE}
        with tempfile.TemporaryDirectory(dir=r'F:\Temp') as directory:
            m._REPORT_FILE=Path(directory)/'report.json'
            m.rpc(1,None,'tools/call',{'name':'observe_scene','arguments':{}},request_id=17)
            checkpoint=json.loads(m._REPORT_FILE.read_text(encoding='utf-8'))
            self.assertFalse(checkpoint['report_complete']);self.assertFalse(checkpoint['ok'])
            self.assertEqual(checkpoint['public_responses'][0]['response']['structuredContent']['errors'][0]['reason'],'original → reason')
            m._REPORT_STATE['blocked_reason']='late assertion failed'
            m._write_report_checkpoint()
            final_attempt=json.loads(m._REPORT_FILE.read_text(encoding='utf-8'))
            self.assertEqual(final_attempt['public_responses'],checkpoint['public_responses'])
            self.assertEqual(final_attempt['blocked_reason'],'late assertion failed')

    def test_cp1251_stdout_accepts_arrow_and_cyrillic_after_utf8_file_write(self):
        m=self.m
        class TargetStdout(io.TextIOWrapper):
            pass
        with tempfile.TemporaryDirectory(dir=r'F:\Temp') as directory:
            path=Path(directory)/'report.json';m._REPORT_FILE=path
            report={'ok':True,'report_complete':True,'message':'Сбой → диагностирован','contract_tools':12}
            byte_stream=io.BytesIO();stream=TargetStdout(byte_stream,encoding='cp1251',errors='strict')
            with patch('sys.stdout',stream),patch('sys.stderr',io.StringIO()):
                self.assertEqual(m._emit_final_report(report,0),0)
                stream.flush()
            file_report=json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(file_report['message'],'Сбой → диагностирован')
            self.assertEqual(file_report['contract_tools'],12)
            self.assertEqual(json.loads(byte_stream.getvalue().decode('cp1251').split('CONFORMANCE_OK')[0])['message'],'Сбой → диагностирован')

    def test_broken_stdout_returns_failure_after_complete_file_is_durable(self):
        m=self.m
        class BrokenStdout:
            def __init__(self,path):self.path=path
            def write(self,_text):
                if not self.path.is_file():raise AssertionError('stdout attempted before report file write')
                raise BrokenPipeError('closed pipe')
            def flush(self):return None
        with tempfile.TemporaryDirectory(dir=r'F:\Temp') as directory:
            path=Path(directory)/'report.json';m._REPORT_FILE=path
            with patch('sys.stdout',BrokenStdout(path)),patch('sys.stderr',io.StringIO()):
                code=m._emit_final_report({'ok':True,'report_complete':True,'contract_tools':12},0)
            self.assertEqual(code,1)
            report=json.loads(path.read_text(encoding='utf-8'))
            self.assertTrue(report['report_complete']);self.assertTrue(report['ok'])

    def test_incomplete_final_report_stays_false_in_file_and_stdout(self):
        m=self.m;trace=[{'tool':'observe_scene','response':{'isError':True,'reason':'primary response retained'}}]
        with tempfile.TemporaryDirectory(dir=r'F:\Temp') as directory:
            path=Path(directory)/'incomplete.json';m._REPORT_FILE=path
            output=io.StringIO()
            report={'report_complete':False,'ok':False,'public_responses':trace,'fixture_cleanup_error_type':'FixtureBlocked'}
            with contextlib.redirect_stdout(output):
                self.assertEqual(m._emit_final_report(report,1),1)
            durable=json.loads(path.read_text(encoding='utf-8'))
            stdout=json.JSONDecoder().raw_decode(output.getvalue())[0]
            for result in (durable,stdout):
                self.assertFalse(result['report_complete']);self.assertFalse(result['ok'])
                self.assertEqual(result['public_responses'][0]['response']['reason'],'primary response retained')
            self.assertIn('CONFORMANCE_FAIL',output.getvalue())

    def test_final_file_write_failure_returns_nonzero(self):
        m=self.m
        with tempfile.TemporaryDirectory(dir=r'F:\Temp') as directory:
            m._REPORT_FILE=Path(directory)/'report.json'
            with patch.object(m,'_write_report_checkpoint',side_effect=OSError('disk unavailable')),patch('sys.stderr',io.StringIO()) as stderr:
                self.assertEqual(m._emit_final_report({'ok':True},0),1)
            self.assertIn('CONFORMANCE_REPORT_WRITE_FAILED',stderr.getvalue())
            self.assertFalse(m._REPORT_FILE.exists())

class MarkerAtomicPublication(unittest.TestCase):
    def setUp(self):
        import sys
        from types import ModuleType

        spec=importlib.util.spec_from_file_location('owned_conformance_host',ROOT/'tests/contract_conformance_host.py')
        self.host=importlib.util.module_from_spec(spec)
        with patch.object(sys,'path',sys.path.copy()), \
             patch.dict(sys.modules,{'bpy':ModuleType('bpy'),'addon_utils':ModuleType('addon_utils')}):
            spec.loader.exec_module(self.host)
        directory=tempfile.TemporaryDirectory(dir=r'F:\Temp')
        self.addCleanup(directory.cleanup)
        self.path=Path(directory.name)/'fixture-pass.json'
        self.path.write_text('{"counter": 1}',encoding='utf-8')

    @unittest.skipUnless(os.name=='nt','Windows replacement contention')
    def test_actual_win5_then_reader_close_publishes_same_temporary(self):
        from threading import Event, Thread

        failed=Event()
        errors=[]
        attempts=[]
        real_replace=Path.replace
        def observe_replace(temporary,target):
            attempts.append(temporary)
            try:
                return real_replace(temporary,target)
            except PermissionError as error:
                if error.winerror==5:
                    failed.set()
                raise

        def publish():
            try:
                self.host.atomic(self.path,{'counter':2})
            except BaseException as error:
                errors.append(error)

        worker=Thread(target=publish)
        with patch.object(Path,'replace',observe_replace), \
             patch.object(Path,'write_text',autospec=True,side_effect=Path.write_text) as write, \
             patch.object(self.host.json,'dumps',wraps=self.host.json.dumps) as serialize:
            with self.path.open('rb') as reader:
                worker.start()
                try:
                    self.assertTrue(failed.wait(2),'Expected an actual WinError 5 while reader holds the target')
                    self.assertEqual(json.loads(reader.read())['counter'],1)
                finally:
                    reader.close()
                    worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors,[])
            serialize.assert_called_once()
            write.assert_called_once()
        self.assertGreaterEqual(len(attempts),2)
        self.assertEqual(set(attempts),{self.path.with_suffix('.writing')})
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['counter'],2)

    @unittest.skipUnless(os.name=='nt','Windows replacement contention')
    def test_actual_persistent_reader_raises_win5_after_deadline(self):
        import time

        started=time.monotonic()
        with self.path.open('rb') as reader:
            with self.assertRaises(PermissionError) as caught:
                self.host.atomic(self.path,{'counter':2})
            self.assertEqual(caught.exception.winerror,5)
            self.assertEqual(json.loads(reader.read())['counter'],1)
        self.assertGreaterEqual(time.monotonic()-started,0.95)
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['counter'],1)
        temporary=self.path.with_suffix('.writing')
        self.assertEqual(json.loads(temporary.read_text(encoding='utf-8'))['counter'],2)

    def test_other_errors_raise_original_after_one_attempt(self):
        from types import SimpleNamespace

        denied=PermissionError('non-Windows Win5')
        denied.winerror=5
        other=PermissionError('another Windows error')
        other.winerror=32
        for name,error in [('nt',other),('nt',OSError('other IO failure')),('posix',denied)]:
            with self.subTest(name=name,error=error), \
                 patch.object(self.host,'os',SimpleNamespace(name=name)), \
                 patch.object(Path,'replace',side_effect=error) as replace:
                with self.assertRaises(OSError) as caught:
                    self.host.atomic(self.path,{'counter':2})
                self.assertIs(caught.exception,error)
                replace.assert_called_once_with(self.path)
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['counter'],1)

    def test_uncontended_replace_succeeds_in_one_attempt(self):
        with patch.object(Path,'replace',autospec=True,side_effect=Path.replace) as replace:
            self.host.atomic(self.path,{'counter':2})
        replace.assert_called_once_with(self.path.with_suffix('.writing'),self.path)
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['counter'],2)


if __name__=='__main__':unittest.main()
