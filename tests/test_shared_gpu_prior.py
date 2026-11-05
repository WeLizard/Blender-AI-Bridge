"""Prior OWN work visibility. Candidate adapter runs only with explicit fixture override."""
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from test_shared_gpu_scheduler import PACKAGE,scheduler,worker,record_owned_exit
from test_shared_gpu_process import Owned

config=importlib.import_module(PACKAGE+'.gpu_config')
CANDIDATE=os.environ.get('BRIDGE_GPU_PRIOR_CANDIDATE_PATH')
if CANDIDATE:
    spec=importlib.util.spec_from_file_location(PACKAGE+'.gpu_config_candidate',CANDIDATE)
    config=importlib.util.module_from_spec(spec);spec.loader.exec_module(config)


class Prior(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='shared-prior-fixture-',dir=r'F:\Temp')
        self.base=Path(self.temp.name);self.root=self.base/'gpu';self.a=scheduler.Scheduler(self.root)
        self.children=[];self.original=[];self.http=[]
        self.render=types.SimpleNamespace(JOB_ROOT=self.base/'private-a/legacy',ACTIVE={})
        self.candidate=types.SimpleNamespace(_STORE=None,ACTIVE={})
        self.comfy=types.SimpleNamespace(BASE_URL='http://127.0.0.1:1',_owned_prompt_state=lambda:self.base/'private-a/prompts.json')
        self.env=patch.dict(os.environ,{'BLENDER_AI_BRIDGE_CANDIDATE_ROOT':''});self.env.start()
    def tearDown(self):
        for process in self.original:
            if process.poll() is None:process.stdin.write(b'\n');process.stdin.flush()
            process.wait(timeout=15);process.stdin.close();record_owned_exit(process)
        for child in self.children:child.close()
        for server,thread in self.http:server.shutdown();server.server_close();thread.join(timeout=5)
        self.env.stop();self.temp.cleanup()
    def adapter(self):
        return config.PriorSources(self.base/'private-a/config',render_module=self.render,candidate_module=self.candidate,comfy_module=self.comfy)
    def child(self,name):
        child=Owned(self.root,name,self.base/name);self.children.append(child);return child
    def legacy(self,owned=False):
        path=self.render.JOB_ROOT/'original-job';path.mkdir(parents=True)
        (path/'job.json').write_text(json.dumps({'job_id':'original-job','status':'running_unattached','created_at':'generation-one'}))
        if owned:
            process=subprocess.Popen([sys.executable,'-c','import sys;sys.stdin.buffer.readline()'],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=dict(os.environ,TEMP=r'F:\Temp',TMP=r'F:\Temp'))
            self.original.append(process);self.render.ACTIVE['original-job']=process
            return process
    def blocked_other(self):
        b=self.child('private-b');b.call('enqueue',task='b')
        self.assertFalse(b.call('offer',task='b')['result']['offered']);return b
    def test_runtime_adapter_gate_exists(self):
        self.assertTrue(hasattr(config,'PriorSources'),'adapter intentionally unapplied until reviewed')
    def test_a_import_blocks_other_process_a_exit_does_not_clear_original_exit_does(self):
        process=self.legacy(owned=True);a=self.child('private-a-owner');adapter=self.adapter();adapter.refresh(self.a)
        old=adapter.snapshot()["identified_records"];b=self.blocked_other()
        a.close();self.a.recover(a.ready['identity'])
        self.assertFalse(b.call('offer',task='b')['result']['offered'])
        process.stdin.write(b'\n');process.stdin.flush();process.wait(timeout=15)
        adapter.refresh(self.a);self.assertEqual(self.a.prior_records(),[])
        self.a.publish_prior(old);self.assertEqual(self.a.prior_records(),[])
        self.assertTrue(b.call('offer',task='b')['result']['offered'])
    def test_unattached_and_missing_journal_never_count_as_completion(self):
        self.legacy();adapter=self.adapter();adapter.refresh(self.a);b=self.blocked_other()
        (self.render.JOB_ROOT/'original-job/job.json').unlink()
        adapter.refresh(self.a)
        self.assertTrue(self.a.prior_records());self.assertFalse(b.call('offer',task='b')['result']['offered'])
    def test_prior_publication_revokes_an_offer_but_not_running_finish(self):
        b=self.child('private-b');b.call('enqueue',task='b');self.assertTrue(b.call('offer',task='b')['result']['offered'])
        self.legacy();self.adapter().refresh(self.a)
        b.send({'action':'run','task':'b'});self.assertIn('ACTIVATION_REFUSED',b.receive()['error'])
        self.assertFalse((self.base/'private-b/b.restored').exists())
    def test_bool_or_client_dict_is_never_prior_completion_proof(self):
        self.legacy();adapter=self.adapter();adapter.refresh(self.a);record=self.a.prior_records()[0]
        for supplied in (True,{'completed':True},None):
            with self.assertRaisesRegex(ValueError,'TECHNICAL_PROOF'):self.a.resolve_prior(record['identity'],supplied)
        self.assertTrue(self.a.prior_records())
    def test_comfy_unknown_and_unreachable_prompt_remain_blocking(self):
        path=self.comfy._owned_prompt_state();path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'unknown-submission':'unknown','known-prompt':'pending'}))
        adapter=self.adapter();adapter.refresh(self.a);b=self.blocked_other()
        self.assertEqual(len(self.a.prior_records()),2)
        path.write_text('{}');adapter.refresh(self.a)
        self.assertEqual(len(self.a.prior_records()),2);self.assertFalse(b.call('offer',task='b')['result']['offered'])
    def test_exact_own_comfy_terminal_history_resolves_without_foreign_interrupt(self):
        calls=[];terminal=[False]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                calls.append(('GET',self.path))
                data={'own-prompt':{'status':{'completed':True}}} if terminal[0] else {}
                raw=json.dumps(data).encode();self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
            def do_POST(self):raise AssertionError('foreign interrupt attempted')
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever);thread.start();self.http.append((server,thread))
        self.comfy.BASE_URL='http://127.0.0.1:'+str(server.server_port)
        path=self.comfy._owned_prompt_state();path.parent.mkdir(parents=True);path.write_text(json.dumps({'own-prompt':'pending'}))
        adapter=self.adapter();adapter.refresh(self.a);self.assertTrue(self.a.prior_records())
        terminal[0]=True;adapter.refresh(self.a);self.assertEqual(self.a.prior_records(),[])
        self.assertEqual(set(calls),{('GET','/history/own-prompt')})
    def test_verified_candidate_receipt_resolves_original_blocker(self):
        store=importlib.import_module(PACKAGE+'.candidate_store').Store(self.base/'private-a/candidate')
        identifier='a'*32;store.directory(identifier).mkdir()
        store.write({'job_id':identifier,'kind':'translate','state':'running','nonce':'original'})
        self.candidate._STORE=store
        adapter=self.adapter();adapter.refresh(self.a);self.assertTrue(self.a.prior_records())
        store.write({'job_id':identifier,'kind':'translate','state':'verified','nonce':'original','exit_code':0})
        adapter.refresh(self.a);self.assertEqual(self.a.prior_records(),[])
    def test_live_original_handle_overrides_unsigned_terminal_label(self):
        process=self.legacy(owned=True)
        path=self.render.JOB_ROOT/'original-job/job.json'
        path.write_text(json.dumps({'job_id':'original-job','status':'completed'}))
        adapter=self.adapter();adapter.refresh(self.a)
        self.assertEqual(len(self.a.prior_records()),1)
        process.stdin.write(b'\n');process.stdin.flush();process.wait(timeout=15)
        adapter.refresh(self.a);self.assertEqual(self.a.prior_records(),[])
    def test_dead32_live33_is_incomplete_but_identified_live_is_published(self):
        env=dict(os.environ,TEMP=r'F:\Temp',TMP=r'F:\Temp')
        dead=subprocess.Popen([sys.executable,'-c','pass'],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=env)
        dead.wait(timeout=15);self.original.append(dead)
        live=subprocess.Popen([sys.executable,'-c','import sys;sys.stdin.buffer.readline()'],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=env)
        self.original.append(live)
        self.render.ACTIVE={**{str(i):dead for i in range(32)},'live33':live}
        adapter=self.adapter();inventory=adapter.snapshot()
        self.assertFalse(inventory['complete'])
        self.assertIn('live33',[r['identity']['original_id'] for r in inventory['identified_records']])
        with self.assertRaisesRegex(ValueError,'INVENTORY_INCOMPLETE'):adapter.refresh(self.a)
        self.assertEqual([r['identity']['original_id'] for r in self.a.prior_records()],['live33'])
        self.render.ACTIVE={'live33':live};adapter.refresh(self.a)
        live.stdin.write(b'\n');live.stdin.flush();live.wait(timeout=15)
        adapter.refresh(self.a);self.assertEqual(self.a.prior_records(),[])
    def test_candidate_history_indexes_and_accept_intents_do_not_poison_gpu(self):
        store=importlib.import_module(PACKAGE+'.candidate_store').Store(self.base/'private-a/candidate')
        for index in range(64):
            identifier=('%032x'%index);store.directory(identifier).mkdir()
            store.write({'job_id':identifier,'kind':'translate','state':'verified'})
            (store.root/('operation-'+identifier+'.json')).write_text('{}')
        accept='f'*32;store.directory(accept).mkdir();store.write({'job_id':accept,'kind':'accept','state':'preparing'})
        self.candidate._STORE=store
        adapter=self.adapter();inventory=adapter.snapshot()
        self.assertTrue(inventory['complete']);self.assertEqual(inventory['identified_records'],[])
        adapter.refresh(self.a);self.assertEqual(self.a.prior_records(),[])
        running='e'*32;store.directory(running).mkdir();store.write({'job_id':running,'kind':'translate','state':'interrupted'})
        adapter.refresh(self.a);self.assertEqual([r['identity']['original_id'] for r in self.a.prior_records()],[running])
    def test_comfy_history_rows_filtered_and_invalid_status_is_local_join_failure(self):
        path=self.comfy._owned_prompt_state();path.parent.mkdir(parents=True)
        path.write_text(json.dumps({str(i):'terminal' for i in range(100)}))
        adapter=self.adapter();adapter.refresh(self.a);self.assertEqual(self.a.prior_records(),[])
        path.write_text(json.dumps({'not-verified-submission':'bogus'}))
        inventory=adapter.snapshot();self.assertFalse(inventory['complete']);self.assertEqual(inventory['identified_records'],[])
        with self.assertRaisesRegex(ValueError,'INVENTORY_INCOMPLETE'):adapter.refresh(self.a)
        self.assertEqual(self.a.prior_records(),[])
        path.write_text('{}');adapter.refresh(self.a)
        self.assertTrue(adapter.snapshot()['complete'])
    def test_running_participant_finishes_normally_after_prior_publication(self):
        b=self.child('private-b');b.call('enqueue',task='b');b.call('offer',task='b')
        b.send({'action':'run','task':'b'});self.assertEqual(b.receive(),{'entered':'b'})
        self.legacy();self.adapter().refresh(self.a)
        b.send({'resume':True});self.assertEqual(b.receive()['result'],{'executed':'b'})
        self.assertTrue((self.base/'private-b/b.restored').is_file())
        self.assertTrue(self.a.prior_records())
    def test_inventory_limit_only_blocks_local_join_not_permanent_global_unknown(self):
        self.render.JOB_ROOT.mkdir(parents=True)
        for index in range(3):(self.render.JOB_ROOT/str(index)).mkdir()
        adapter=self.adapter();adapter.DIRECTORY_LIMIT=1
        with self.assertRaisesRegex(ValueError,'INVENTORY_INCOMPLETE'):adapter.refresh(self.a)
        self.assertEqual(self.a.prior_records(),[])
        adapter.DIRECTORY_LIMIT=4096;adapter.refresh(self.a)
        self.assertTrue(adapter.snapshot()['complete'])

    def test_empty_candidate_root_without_key_is_not_unresolved_work(self):
        root=self.base/'empty-candidate';root.mkdir()
        self.candidate._STORE=types.SimpleNamespace(root=root)
        adapter=self.adapter();inventory=adapter.snapshot()
        self.assertTrue(inventory['complete']);self.assertEqual(inventory['identified_records'],[])
        adapter.refresh(self.a);self.assertEqual(self.a.prior_records(),[])

    def test_disabled_default_never_constructs_source_reader(self):
        previous=config._STATE;config._STATE=None
        try:
            with patch.object(config,'PriorSources',side_effect=AssertionError('unconfigured scan')):
                config.initialize(self.base/'empty-config.json');self.assertIsNone(config.require())
        finally:config._STATE=previous
    def test_complete_inventory_retry_arms_only_after_publication_and_once(self):
        previous=config._STATE;config._STATE=None
        path=self.base/'gpu.json';path.write_text(json.dumps({'version':1,'shared_gpu_root':str(self.root)}))
        self.render.JOB_ROOT.mkdir(parents=True)
        for index in range(3):(self.render.JOB_ROOT/str(index)).mkdir()
        adapter=self.adapter();adapter.DIRECTORY_LIMIT=1
        calls=[]
        def arm(engine,*args):
            self.assertTrue(adapter.snapshot()['complete'])
            calls.append('after_complete_publication')
            return types.SimpleNamespace(identity={'family_epoch':'fixture','worker_epoch':'fixture'})
        try:
            with patch.object(config,'PriorSources',return_value=adapter),patch.object(worker,'process_owner',side_effect=arm):
                config.initialize(path);self.assertIsNone(config._STATE['owner'])
                with self.assertRaisesRegex(ValueError,'INVENTORY_INCOMPLETE'):config.require()
                adapter.DIRECTORY_LIMIT=4096
                config.require();config.require()
                self.assertEqual(calls,['after_complete_publication'])
                self.assertIsNone(config._STATE['join_failed'])
        finally:config._STATE=previous

    def test_configured_shared_mode_blocks_legacy_queue_autolaunch_before_popen(self):
        import ast
        from unittest.mock import Mock
        admission=importlib.import_module(PACKAGE+'.worker_admission')
        previous=config._STATE;config._STATE=None
        path=self.base/'gpu.json';path.write_text(json.dumps({'version':1,'shared_gpu_root':str(self.root)}))
        record={'job_id':'a'*16,'status':'queued','log_path':str(self.base/'old.log'),'command':['not-executed']}
        source=ast.parse((Path(__file__).resolve().parents[1]/'addon/blender_ai_bridge/tools/render_jobs.py').read_text())
        functions=[n for n in source.body if isinstance(n,ast.FunctionDef) and n.name in {'_launch','_start_next_queued','_queue_tick'}]
        popen=Mock(side_effect=AssertionError('unticketed spawn reached'))
        # Explicit producer component seams: this test exercises the REAL shared admission denial.
        trusted_read=Mock(return_value=record);writer_guard=Mock(return_value=None)
        namespace={'worker_admission':admission,'subprocess':types.SimpleNamespace(Popen=popen),'Path':Path,'_job_path':lambda *a:self.base,
                   'CREATE_NO_WINDOW':0,'_now':lambda:'now','_write_record':Mock(side_effect=AssertionError('denied queue changed producer record')),'ACTIVE':{},
                   '_read_record':trusted_read,'_writer_guard':writer_guard,'_is_future':lambda row:row is record,'_recovery_resolved':lambda row:False,
                   'QUEUE_TIMER':{'scheduled':True},'_running_job':lambda:None,'_queued_records':lambda:[record],
                   '_schedule_queue_timer':lambda:None}
        try:
            with patch.dict(admission.GUARDS,{},clear=True),patch.object(config,'PriorSources',return_value=self.adapter()),patch.object(worker,'process_owner',return_value=types.SimpleNamespace(identity={'family_epoch':'f','worker_epoch':'w'})):
                config.initialize(path)
                exec(compile(ast.Module(body=functions,type_ignores=[]),'actual_legacy_queue','exec'),namespace)
                with patch.object(admission,'blocker',wraps=admission.blocker) as actual_blocker:
                    namespace['_queue_tick']()
                actual_blocker.assert_called_once_with('legacy_render')
                trusted_read.assert_called_once_with(record['job_id'])
                self.assertEqual(writer_guard.call_count,2)
                self.assertTrue(all(call.args==(record,) for call in writer_guard.call_args_list))
                self.assertFalse(Path(record['log_path']).exists())
                result=record
                self.assertEqual(result['status'],'queued')
                popen.assert_not_called()
        finally:config._STATE=previous

    def test_failed_shared_join_still_denies_candidate_and_legacy_producer_admission(self):
        import ast
        admission=importlib.import_module(PACKAGE+'.worker_admission')
        previous=config._STATE;config._STATE=None
        path=self.base/'gpu.json';path.write_text(json.dumps({'version':1,'shared_gpu_root':str(self.root)}))
        source=ast.parse((Path(__file__).resolve().parents[1]/'addon/blender_ai_bridge/tools/candidate_tasks.py').read_text())
        function=next(n for n in source.body if isinstance(n,ast.FunctionDef) and n.name=='_admit')
        namespace={'worker_admission':admission,'_blocker':lambda:None,'Refusal':lambda code,message:ValueError(code+': '+message)}
        try:
            with patch.dict(admission.GUARDS,{},clear=True),patch.object(config,'PriorSources',return_value=self.adapter()),patch.object(scheduler.Scheduler,'publish_prior',side_effect=OSError('join publication failed')):
                config.initialize(path)
                self.assertIsNone(config._STATE['owner'])
                self.assertEqual(admission.blocker('legacy_render'),'SHARED_GPU_UNINTEGRATED_ASYNC_FORBIDDEN')
                exec(compile(ast.Module(body=[function],type_ignores=[]),'actual_candidate_admission','exec'),namespace)
                with self.assertRaisesRegex(ValueError,'UNINTEGRATED_ASYNC_FORBIDDEN'):namespace['_admit']()
        finally:config._STATE=previous
    def test_default_empty_keeps_async_producer_baseline_and_registration_is_idempotent(self):
        admission=importlib.import_module(PACKAGE+'.worker_admission')
        previous=config._STATE;config._STATE=None
        path=self.base/'gpu.json';path.write_text(json.dumps({'version':1,'shared_gpu_root':''}))
        try:
            with patch.dict(admission.GUARDS,{},clear=True),patch.object(config,'PriorSources',side_effect=AssertionError('must not scan')):
                config.initialize(path)
                self.assertIsNone(admission.blocker('legacy_render'))
                first=admission.GUARDS['shared_gpu']
                config.initialize(path)
                self.assertEqual(list(admission.GUARDS),['shared_gpu'])
                self.assertIs(admission.GUARDS['shared_gpu'],first)
                self.assertIsNone(admission.blocker('candidate'))
        finally:config._STATE=previous

    def test_publication_error_never_arms_lifetime_or_falls_back(self):
        previous=config._STATE;config._STATE=None
        path=self.base/'gpu.json';path.write_text(json.dumps({'version':1,'shared_gpu_root':str(self.root)}))
        adapter=self.adapter()
        try:
            with patch.object(config,'PriorSources',return_value=adapter),patch.object(scheduler.Scheduler,'publish_prior',side_effect=OSError('fixture unavailable')),patch.object(worker,'process_owner',side_effect=AssertionError('must not arm')):
                config.initialize(path)
                with self.assertRaisesRegex(ValueError,'BLOCKED'):config.require()
                self.assertIsNone(config._STATE['owner'])
        finally:config._STATE=previous


if __name__=='__main__':unittest.main()
