"""Portable evidence-based recovery gates; no Blender or process execution."""
import importlib
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from test_shared_gpu_scheduler import PACKAGE, scheduler

journal=importlib.import_module(PACKAGE+'.candidate_store')
slot_store=importlib.import_module(PACKAGE+'.slot_store')
locks=importlib.import_module(PACKAGE+'.slot_lock')


def tree(root):
    result={}
    for p in root.rglob('*'):
        if p.is_file():
            try:value=p.read_bytes()
            except PermissionError:
                stat=p.stat();value=('locked',stat.st_size,stat.st_mtime_ns,stat.st_ino)
            result[p.relative_to(root).as_posix()]=value
    return result


def assert_open_receipt_preflight(test, package, *, candidate=None, legacy=None):
    import sys,types,threading
    empty_candidate=types.SimpleNamespace(_blocker=lambda:None,EPOCH='empty',_STORE=None,ACTIVE={})
    empty_legacy=types.SimpleNamespace(_admission_blocker=lambda:None,JOB_ROOT=Path(test.tmp.name)/'absent',ACTIVE={},WRITE_GENERATION=0)
    modules={package+'.candidate_tasks':candidate or empty_candidate,package+'.render_jobs':legacy or empty_legacy,
             package.rsplit('.',1)[0]+'.server':types.SimpleNamespace(STATE={}),
             package+'.comfy_jobs':types.SimpleNamespace(assert_slot_entry=lambda:None)}
    with patch.dict(sys.modules,modules):
        slots=importlib.import_module(package+'.slots')
        manager=slots.Manager.__new__(slots.Manager)
        manager.db=importlib.import_module(package+'.slot_store').Store(Path(test.tmp.name)/'entry-slots')
        manager.lock=threading.RLock();manager.active={};manager.cleanup_tasks={}
        manager.authority=types.SimpleNamespace(queue=[],lease=None)
        manager.config={'max_slots':4,'reservation_mb':128,'safety_mb':128}
        original=test.recovery.resolved;calls=[]
        def guarded(*args,**kwargs):
            test.assertFalse(manager.lock._is_owned(),'candidate/legacy artifact proof IO under open family mutex')
            calls.append(args[2]);return original(*args,**kwargs)
        with patch.object(test.recovery,'resolved',side_effect=guarded),patch.object(slots.slot_config,'available_memory_mb',return_value=0),patch.object(slots.subprocess,'Popen',side_effect=AssertionError('preflight test spawned worker')):
            with test.assertRaisesRegex(ValueError,'insufficient measured available RAM'):
                manager.open('live','proof-preflight',1,'preflight-receipt')
        test.assertTrue(calls,'actual existing receipt was never checked')


class ExistingOnly(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=r'F:\Temp',prefix='recovery-')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)

    def test_missing_roots_keys_and_locks_are_never_created(self):
        for factory in (lambda p:journal.Store(p,create=False),lambda p:slot_store.Store(p,create=False),scheduler.Scheduler.open_existing):
            root=self.root/'absent'
            with self.assertRaises((ValueError,OSError)):
                factory(root)
            self.assertFalse(root.exists())
        root=self.root/'existing';root.mkdir()
        before=tree(self.root)
        for factory in (lambda p:journal.Store(p,create=False),lambda p:slot_store.Store(p,create=False),scheduler.Scheduler.open_existing,lambda p:locks.CoordinatorLock(p,create=False)):
            with self.assertRaises((ValueError,OSError)):
                factory(root)
            self.assertEqual(tree(self.root),before)

    def test_existing_scheduler_does_not_reconcile_or_write(self):
        root=self.root/'gpu';scheduler.Scheduler(root)
        before=tree(root)
        with patch.object(scheduler.Scheduler,'_write',side_effect=AssertionError('read-only write')):
            opened=scheduler.Scheduler.open_existing(root)
            with opened._lock():opened._validate_identity(opened._read())
        self.assertEqual(tree(root),before)

    def test_existing_stores_read_without_modification(self):
        for factory in (journal.Store,slot_store.Store):
            root=self.root/factory.__module__.rsplit('.',1)[-1]
            original=factory(root);before=tree(root)
            opened=factory(root,create=False)
            self.assertEqual(opened.key,original.key)
            self.assertEqual(tree(root),before)

    def test_existing_empty_and_replaced_scheduler_locks_never_repaired(self):
        root=self.root/'gpu';scheduler.Scheduler(root)
        path=root/'.transaction'/'.coordinator-lock'
        original=path.read_bytes();path.write_bytes(b'')
        before=tree(root)
        with self.assertRaises(ValueError):scheduler.Scheduler.open_existing(root)
        self.assertEqual(tree(root),before)
        path.write_bytes(original)
        path.rename(path.with_name('old-retained-lock'));path.write_bytes(original)
        before=tree(root)
        with self.assertRaises(ValueError):scheduler.Scheduler.open_existing(root)
        self.assertEqual(tree(root),before)


class Overlay(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=r'F:\Temp',prefix='recovery-overlay-')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.db=journal.Store(self.root)
        self.identifier='a'*32
        self.directory=self.db.directory(self.identifier);self.directory.mkdir()
        self.record={'job_id':self.identifier,'kind':'translate','state':'interrupted'}
        self.db.write(self.record)
        self.recovery=importlib.import_module(PACKAGE+'.recovery')
        self.proof={'type':'retained_original_exit','exit_code':0,'drainer_done':True}
        self.binding=self.recovery.Binding('candidate',self.identifier,self.root,self.db.key,
            self.db.path(self.identifier),lambda:dict(self.proof),config={'root':str(self.root)})
        self.addCleanup(patch.stopall)
        patch.object(self.recovery,'_admin',return_value={'principal_id':'admin','host_epoch':'host'}).start()
        patch.object(self.recovery,'_resolve',return_value=self.binding).start()

    def test_preview_zero_mutations_and_apply_retains_original_replay_first(self):
        before=tree(self.root)
        preview=self.recovery.recovery_preview('candidate',self.identifier)
        self.assertTrue(preview['eligible']);self.assertEqual(tree(self.root),before)
        receipt=self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.assertEqual(receipt['payload']['state'],'resolved_retained')
        self.assertEqual({k:v for k,v in tree(self.root).items() if not k.startswith('.recovery/')},before)
        self.assertTrue(self.recovery.resolved(self.root,self.db.key,'candidate',self.identifier,self.record))
        # A lost response is replayed from the signed receipt before proof availability.
        self.binding.evidence=lambda:(_ for _ in ()).throw(ValueError('EVIDENCE_UNAVAILABLE'))
        self.assertEqual(self.recovery.recovery_apply(preview['preview'],preview['preview_digest']),receipt)

    def test_stale_source_and_forged_preview_never_commit(self):
        preview=self.recovery.recovery_preview('candidate',self.identifier)
        self.db.write(dict(self.record,state='running'))
        with self.assertRaisesRegex(ValueError,'PREVIEW_STALE'):
            self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.assertFalse((self.root/'.recovery').exists())
        forged=dict(preview['preview']);forged['hmac_sha256']='0'*64
        with self.assertRaisesRegex(ValueError,'PREVIEW_INVALID'):
            self.recovery.recovery_apply(forged,preview['preview_digest'])

    def test_unavailable_proof_is_not_success_and_has_no_writes(self):
        self.binding.evidence=lambda:(_ for _ in ()).throw(ValueError('EVIDENCE_UNAVAILABLE: live worker'))
        before=tree(self.root)
        preview=self.recovery.recovery_preview('candidate',self.identifier)
        self.assertFalse(preview['eligible']);self.assertIsNone(preview['preview'])
        self.assertEqual(tree(self.root),before)

    def test_artifact_dependency_and_environment_changes_fail_closed(self):
        artifact=self.directory/'result.json';artifact.write_text('{}')
        self.binding.artifacts=(artifact,)
        preview=self.recovery.recovery_preview('candidate',self.identifier)
        artifact.write_text('{"changed":true}')
        with self.assertRaisesRegex(ValueError,'PREVIEW_STALE'):
            self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        dependencies=[];self.binding.dependencies=lambda:list(dependencies)
        preview=self.recovery.recovery_preview('candidate',self.identifier)
        dependencies.append({'job_id':'sibling'})
        with self.assertRaisesRegex(ValueError,'PREVIEW_STALE'):
            self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        import os
        with patch.dict(os.environ,{'RECOVERY_TEST_CONFIG':'old'}):
            self.binding.config={'environment':{'RECOVERY_TEST_CONFIG':'old'}}
            preview=self.recovery.recovery_preview('candidate',self.identifier)
            os.environ['RECOVERY_TEST_CONFIG']='new'
            with self.assertRaisesRegex(ValueError,'PREVIEW_STALE'):
                self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.assertFalse((self.root/'.recovery').exists())

    def test_actual_node_full_response_roundtrip_keeps_token_and_durable_large_ints_exact(self):
        import json,os,shutil,subprocess
        from s3_test_support import retain_owned
        node=shutil.which('node')
        if node is None:self.skipTest('Node unavailable: actual JavaScript wire codec gate not exercised')
        large=2**63+123457
        self.proof['large_counter']=large
        dependencies=[{'job_id':'b'*32,'file_identity':[large+1,large+2],'evidence_counter':large+3}]
        self.binding.dependencies=lambda:dependencies
        before=tree(self.root)
        response=self.recovery.recovery_preview('candidate',self.identifier);self.assertTrue(response['eligible'])
        process=subprocess.Popen([node,'-e',"let s='';process.stdin.setEncoding('utf8');process.stdin.on('data',c=>s+=c);process.stdin.on('end',()=>process.stdout.write(JSON.stringify(JSON.parse(s))));"],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
            env=dict(os.environ,TEMP=r'F:\Temp',TMP=r'F:\Temp'),cwd=self.root)
        retain_owned(self,process)
        stdout,stderr=process.communicate(json.dumps(response,ensure_ascii=False).encode('utf-8'),timeout=10)
        self.assertEqual(process.returncode,0,stderr.decode('utf-8',errors='replace'))
        received=json.loads(stdout)
        self.assertNotEqual(received['snapshot']['proof']['large_counter'],large,'actual JS number codec did not exercise precision loss')
        receipt=self.recovery.recovery_apply(received['preview'],received['preview_digest'])
        self.assertIsInstance(received['preview']['payload'],str)
        self.assertEqual(receipt['payload']['snapshot'],response['snapshot'])
        self.assertEqual(receipt['payload']['snapshot']['proof']['large_counter'],large)
        self.assertEqual(receipt['payload']['snapshot']['dependencies'],dependencies)
        self.binding.evidence=lambda:(_ for _ in ()).throw(ValueError('EVIDENCE_UNAVAILABLE'))
        self.assertEqual(self.recovery.recovery_apply(received['preview'],received['preview_digest']),receipt)
        saved=journal.read_json(self.recovery._resolution_path(self.binding,self.recovery._digest(self.record)),128*1024)
        self.assertEqual(saved,receipt)
        self.assertEqual({k:v for k,v in tree(self.root).items() if not k.startswith('.recovery/')},before)

    def test_wire_strict_shape_json_canonical_and_domains_refuse_before_key_routing(self):
        import json
        response=self.recovery.recovery_preview('candidate',self.identifier);token=response['preview']
        document=json.loads(token['payload']);canonical=token['payload']
        malformed=['', 'null', '[]', '{}', canonical+' ',json.dumps(document,indent=2),
            '{"domain":"x","domain":"y","snapshot":{}}',
            '{"domain":"x","snapshot":{"number":NaN}}',
            '{"domain":"x","snapshot":{"number":Infinity}}',
            '{"domain":"x","snapshot":{"number":1e309}}',
            '['*1500+'0'+']'*1500,
            journal.encoded(dict(document,domain='bridge-recovery-preview-v1')).decode(),
            journal.encoded(dict(document,extra='not allowed')).decode()]
        cases=[journal.signed(value,self.db.key) for value in malformed]
        cases += [journal.signed(document,self.db.key),dict(token,extra=True),{'payload':canonical},
            dict(token,hmac_sha256='bad'),{'payload':'\ud800','hmac_sha256':'0'*64}]
        before=tree(self.root)
        with patch.object(self.recovery,'_resolve',side_effect=AssertionError('malformed token reached key/source routing')):
            for value in cases:
                with self.subTest(case=type(value.get('payload')).__name__,length=len(str(value.get('payload')))):
                    with self.assertRaisesRegex(ValueError,'PREVIEW_INVALID'):
                        self.recovery.recovery_apply(value,response['preview_digest'])
        self.assertEqual(tree(self.root),before)

    def test_wire_utf8_budget_and_actual_receipt_envelope_budget_refuse_without_writes(self):
        import json
        response=self.recovery.recovery_preview('candidate',self.identifier)
        document=json.loads(response['preview']['payload']);document['snapshot']['proof']['padding']='Ж'*(self.recovery.MAX_PREVIEW_BYTES//2)
        oversized=journal.signed(journal.encoded(document).decode(),self.db.key)
        self.assertLess(len(oversized['payload']),self.recovery.MAX_PREVIEW_BYTES)
        before=tree(self.root)
        with patch.object(self.recovery,'_resolve',side_effect=AssertionError('oversized wire token reached key/source routing')):
            with self.assertRaisesRegex(ValueError,'PREVIEW_INVALID'):
                self.recovery.recovery_apply(oversized,response['preview_digest'])
        self.assertEqual(tree(self.root),before)
        self.proof['padding']=''
        small=self.recovery.recovery_preview('candidate',self.identifier)
        snapshot=small['snapshot'];snapshot_bytes=len(journal.encoded(snapshot))
        self.proof['padding']='x'*(self.recovery.MAX_RECEIPT_BYTES-snapshot_bytes-1)
        # The snapshot alone fits, but the ACTUAL signed compact archive envelope does not.
        bounded_snapshot,_=self.binding.snapshot(self.recovery._admin(),dict(self.proof))
        self.assertLess(len(journal.encoded(bounded_snapshot)),self.recovery.MAX_RECEIPT_BYTES)
        full=journal.signed({'domain':self.recovery.RECEIPT_DOMAIN,'state':'resolved_retained',
            'preview_digest':self.recovery._digest(bounded_snapshot),'snapshot':bounded_snapshot},self.db.key)
        self.assertGreater(len(journal.encoded(full)),self.recovery.MAX_RECEIPT_BYTES)
        self.assertFalse(self.recovery.recovery_preview('candidate',self.identifier)['eligible'])
        forged_wire=journal.signed(journal.encoded({'domain':self.recovery.DOMAIN,'snapshot':bounded_snapshot}).decode(),self.db.key)
        with self.assertRaises(ValueError):self.recovery.recovery_apply(forged_wire,self.recovery._digest(bounded_snapshot))
        self.assertEqual(tree(self.root),before)

    def test_wire_valid_string_tamper_digest_and_schema_preserve_failclosed(self):
        import json
        schema=importlib.import_module(PACKAGE+'.schema')
        response=self.recovery.recovery_preview('candidate',self.identifier);token=response['preview']
        arguments={'preview':token,'preview_digest':response['preview_digest']}
        spec=self.recovery.TOOLS['recovery_apply']['inputSchema']
        self.assertEqual(schema.validate(arguments,spec),[])
        self.assertTrue(schema.validate(dict(arguments,preview=journal.signed(json.loads(token['payload']),self.db.key)),spec))
        self.assertTrue(schema.validate(dict(arguments,preview=dict(token,extra=True)),spec))
        self.assertEqual(spec['properties']['preview']['properties']['payload']['maxLength'],self.recovery.MAX_PREVIEW_BYTES)
        before=tree(self.root);tampered=json.loads(token['payload']);tampered['snapshot']['proof']['exit_code']=5
        bad=dict(token,payload=journal.encoded(tampered).decode())
        for value,digest in [(bad,response['preview_digest']),(dict(token,hmac_sha256='0'*64),response['preview_digest']),(token,'0'*64),(token,'invalid'),(dict(token,payload='x'*(self.recovery.MAX_PREVIEW_BYTES+1)),response['preview_digest'])]:
            with self.assertRaisesRegex(ValueError,'PREVIEW_INVALID'):self.recovery.recovery_apply(value,digest)
        self.assertEqual(tree(self.root),before)

    def test_archive_full_never_gc_or_delete_originals(self):
        first=self.recovery.recovery_preview('candidate',self.identifier)
        with patch.object(self.recovery,'MAX_RECEIPTS',1):
            receipt=self.recovery.recovery_apply(first['preview'],first['preview_digest'])
            second='b'*32;directory=self.db.directory(second);directory.mkdir()
            record=dict(self.record,job_id=second);self.db.write(record)
            other=self.recovery.Binding('candidate',second,self.root,self.db.key,self.db.path(second),lambda:dict(self.proof),config=self.binding.config)
            with patch.object(self.recovery,'_resolve',return_value=other):
                preview=self.recovery.recovery_preview('candidate',second)
                before=tree(self.root)
                with self.assertRaisesRegex(ValueError,'RECOVERY_ARCHIVE_FULL'):
                    self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
                self.assertEqual(tree(self.root),before)
            self.assertEqual(self.recovery.recovery_apply(first['preview'],first['preview_digest']),receipt)
        self.assertEqual(self.db.read(self.identifier),self.record)


class SharedEvidence(unittest.TestCase):
    def setUp(self):
        ExistingOnly.setUp(self)
        self.recovery=importlib.import_module(PACKAGE+'.recovery')
        self.gpu_config=importlib.import_module(PACKAGE+'.gpu_config')
        self.worker=importlib.import_module(PACKAGE+'.gpu_worker')
        self.scheduler=scheduler.Scheduler(self.root/'gpu')
        self.config=self.root/'gpu-config.json'
        self.config.write_text('{"version":1,"shared_gpu_root":""}')
        self.addCleanup(patch.stopall)
        patch.dict('os.environ',{self.gpu_config.ENV:str(self.scheduler.root)}).start()
        patch.object(self.gpu_config,'_STATE',{'scheduler':self.scheduler,'raw':str(self.scheduler.root),'path':self.config,'prior':None}).start()
        patch.object(self.recovery,'_admin',return_value={'principal_id':'admin','host_epoch':'host'}).start()

    def arm(self,letter,held=False):
        owner={'family_epoch':letter*32,'worker_epoch':letter*32}
        path=self.scheduler.root/'lifetimes'/(self.scheduler.owner_key(owner)+'.lock')
        handle=path.open('x+b',buffering=0);handle.write(b'0')
        if held:self.worker._lock(handle)
        self.addCleanup(handle.close)
        self.scheduler.register(owner,scheduler.file_identity(path))
        return owner,handle

    def test_terminal_task_with_live_owner_resolves_only_task(self):
        owner,handle=self.arm('a',True)
        ticket=self.scheduler.enqueue(owner,'task','1'*32)
        self.assertTrue(self.scheduler.offer(ticket)['offered'])
        self.assertTrue(self.scheduler.activate(ticket)['entered'])
        self.scheduler.finish(ticket)
        before=tree(self.scheduler.root)
        task=self.recovery.recovery_preview('gpu_task',self.scheduler.task_key({k:ticket[k] for k in ('scheduler_epoch','family_epoch','worker_epoch','task_id','reservation_nonce')}))
        self.assertTrue(task['eligible'],task)
        self.assertEqual(tree(self.scheduler.root),before)
        self.recovery.recovery_apply(task['preview'],task['preview_digest'])
        whole=self.recovery.recovery_preview('gpu_owner',self.scheduler.owner_key(owner))
        self.assertFalse(whole['eligible'])
        self.assertIn(self.scheduler.owner_key(owner),self.scheduler._read()['owners'])
        self.assertFalse(self.scheduler.activate(ticket)['entered'])

    def test_owner_overlay_preserves_raw_rows_and_unblocks_peer_only(self):
        owner,_handle=self.arm('a')
        old=self.scheduler.enqueue(owner,'old','1'*32)
        self.scheduler.offer(old);self.scheduler.activate(old)
        peer,_handle=self.arm('b',True)
        waiting=self.scheduler.enqueue(peer,'peer','2'*32)
        preview=self.recovery.recovery_preview('gpu_owner',self.scheduler.owner_key(owner))
        self.assertTrue(preview['eligible'],preview)
        before=(self.scheduler.root/'ledger.json').read_bytes()
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.assertEqual((self.scheduler.root/'ledger.json').read_bytes(),before)
        self.assertFalse(self.scheduler.activate(old)['entered'])
        self.scheduler.cancel(old);self.scheduler.finish(old);self.scheduler.recover(owner);self.scheduler.recover_all();self.scheduler.health()
        self.assertEqual((self.scheduler.root/'ledger.json').read_bytes(),before)
        self.assertFalse(self.scheduler.family_busy(owner['family_epoch']))
        self.assertFalse(self.scheduler.owner_busy(owner))
        with self.assertRaisesRegex(ValueError,'GPU_OWNER_RETIRED'):
            self.scheduler.enqueue(owner,'new','3'*32)
        raw=self.scheduler._read()
        oldkey=self.scheduler.task_key({k:old[k] for k in ('scheduler_epoch','family_epoch','worker_epoch','task_id','reservation_nonce')})
        self.assertEqual(raw['records'][oldkey]['state'],'running')
        self.assertTrue(self.scheduler.offer(waiting)['offered'])
        self.assertEqual(self.scheduler._read()['records'][oldkey],raw['records'][oldkey])

    def test_new_owner_ticket_invalidates_preview_before_commit(self):
        owner,_handle=self.arm('a')
        self.scheduler.enqueue(owner,'old','1'*32)
        preview=self.recovery.recovery_preview('gpu_owner',self.scheduler.owner_key(owner))
        self.assertTrue(preview['eligible'])
        self.scheduler.enqueue(owner,'new','2'*32)
        with self.assertRaisesRegex(ValueError,'PREVIEW_STALE'):
            self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.assertFalse((self.scheduler.root/'.recovery').exists())

    def test_prior_original_wait_resolves_only_exact_source_other_prior_remains(self):
        import types
        owned,_finish=owned_cpu_worker(self)
        source=self.gpu_config.PriorSources.source('legacy_render',self.root/'old-journal')
        identity={'source_namespace':source['namespace'],'original_id':'8'*32,'kind':'legacy_render'}
        record={'identity':identity,'state':'prior_work_blocker','evidence_digest':'d'*64,'unknown_reason':'own original worker'}
        other={'identity':dict(identity,original_id='9'*32),'state':'prior_work_blocker','evidence_digest':'e'*64,'unknown_reason':'other own worker unknown'}
        self.scheduler.publish_prior([record,other])
        self.gpu_config._STATE['prior']=types.SimpleNamespace(sources=[source],retained={(source['namespace'],identity['original_id']):(owned['process'],owned['reader'])})
        key=self.scheduler.prior_key(identity)
        self.assertFalse(self.recovery.recovery_preview('gpu_prior',key)['eligible'])
        owned['process'].stdin.write(b'exit\n');owned['process'].stdin.flush();owned['process'].wait(timeout=5)
        owned['reader'].join(timeout=5);self.assertFalse(owned['reader'].is_alive())
        preview=self.recovery.recovery_preview('gpu_prior',key)
        self.assertTrue(preview['eligible'],preview)
        before=(self.scheduler.root/'ledger.json').read_bytes()
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.assertEqual(self.scheduler.prior_records(),[other])
        self.assertTrue(self.scheduler.health()['blocked'])
        self.assertEqual((self.scheduler.root/'ledger.json').read_bytes(),before)
        with self.scheduler.transaction() as doc:doc['prior_work'][key]['evidence_digest']='f'*64
        self.assertEqual(len(self.scheduler.prior_records()),2)



    def test_archive_first_terminal_receipt_is_readonly_even_when_ledger_commit_lost(self):
        owner,_handle=self.arm('a',True)
        ticket=self.scheduler.enqueue(owner,'task','1'*32)
        self.scheduler.offer(ticket);self.scheduler.activate(ticket)
        with patch.object(self.scheduler,'_write',side_effect=OSError('injected ledger commit loss')):
            with self.assertRaises(OSError):self.scheduler.finish(ticket)
        before=(self.scheduler.root/'ledger.json').read_bytes()
        key=self.scheduler.task_key({k:ticket[k] for k in ('scheduler_epoch','family_epoch','worker_epoch','task_id','reservation_nonce')})
        with patch.object(scheduler.Scheduler,'_write',side_effect=AssertionError('preview wrote ledger')):
            preview=self.recovery.recovery_preview('gpu_task',key)
        self.assertTrue(preview['eligible'],preview)
        self.assertEqual(preview['snapshot']['proof']['state'],'finished')
        self.assertEqual((self.scheduler.root/'ledger.json').read_bytes(),before)
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.scheduler.health();self.scheduler.recover_all();self.scheduler.status_identity({k:ticket[k] for k in ('scheduler_epoch','family_epoch','worker_epoch','task_id','reservation_nonce')})
        self.assertEqual((self.scheduler.root/'ledger.json').read_bytes(),before,'archive-first recovery must retain selected raw original')

    def test_owner_apply_rechecks_lifetime_samefile(self):
        owner,_handle=self.arm('a')
        ticket=self.scheduler.enqueue(owner,'old','1'*32);self.scheduler.offer(ticket);self.scheduler.activate(ticket)
        preview=self.recovery.recovery_preview('gpu_owner',self.scheduler.owner_key(owner))
        path=self.scheduler.root/'lifetimes'/(self.scheduler.owner_key(owner)+'.lock')
        _handle.close()
        path.rename(path.with_name('old-lifetime-retained'));path.write_bytes(b'0')
        with self.assertRaisesRegex(ValueError,'EVIDENCE_UNAVAILABLE'):
            self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.assertFalse((self.scheduler.root/'.recovery').exists())

    def test_new_ticket_between_snapshot_and_same_oslock_commit_is_stale(self):
        import threading
        from contextlib import contextmanager
        owner,_handle=self.arm('a');self.scheduler.enqueue(owner,'old','1'*32)
        key=self.scheduler.owner_key(owner)
        preview=self.recovery.recovery_preview('gpu_owner',key)
        prepared=threading.Event();release=threading.Event();errors=[];results=[]
        original=self.recovery._resolve
        def resolve(*args):
            binding=original(*args);lock=binding.commit_lock
            @contextmanager
            def barrier():
                prepared.set()
                if not release.wait(3):raise AssertionError('test commit barrier timeout')
                with lock():yield
            binding.commit_lock=barrier;return binding
        def apply():
            try:results.append(self.recovery.recovery_apply(preview['preview'],preview['preview_digest']))
            except BaseException as exc:errors.append(exc)
        with patch.object(self.recovery,'_resolve',side_effect=resolve):
            thread=threading.Thread(target=apply,name='recovery-cas-test');thread.start()
            try:
                self.assertTrue(prepared.wait(3))
                self.scheduler.enqueue(owner,'new','2'*32)
            finally:release.set();thread.join(timeout=5)
        self.assertFalse(thread.is_alive());self.assertEqual(results,[])
        self.assertEqual([str(exc) for exc in errors],['PREVIEW_STALE'])
        archive=self.scheduler.root/'.recovery'/'receipts'
        self.assertFalse(archive.exists() and any(archive.iterdir()))


    def test_commit_and_peer_offer_share_the_existing_scheduler_oslock(self):
        import threading
        owner,_handle=self.arm('a');old=self.scheduler.enqueue(owner,'old','1'*32)
        self.scheduler.offer(old);self.scheduler.activate(old)
        peer,_handle=self.arm('b',True);waiting=self.scheduler.enqueue(peer,'peer','2'*32)
        preview=self.recovery.recovery_preview('gpu_owner',self.scheduler.owner_key(owner))
        entered=threading.Event();release=threading.Event();busy=threading.Event();errors=[];applied=[];offered=[]
        original_atomic=self.recovery.atomic;original_lock=scheduler.CoordinatorLock
        def atomic(path,payload):
            if Path(path).parent.name=='receipts':
                entered.set()
                if not release.wait(3):raise AssertionError('receipt commit barrier timeout')
            return original_atomic(path,payload)
        def lock(*args,**kwargs):
            try:return original_lock(*args,**kwargs)
            except ValueError:
                if threading.current_thread().name=='D-peer':busy.set()
                raise
        def invoke(fn,target):
            try:target.append(fn())
            except BaseException as exc:errors.append(exc)
        with patch.object(self.recovery,'atomic',side_effect=atomic),patch.object(scheduler,'CoordinatorLock',side_effect=lock):
            a=threading.Thread(target=invoke,args=(lambda:self.recovery.recovery_apply(preview['preview'],preview['preview_digest']),applied),name='D-apply')
            b=threading.Thread(target=invoke,args=(lambda:self.scheduler.offer(waiting),offered),name='D-peer')
            a.start()
            try:
                self.assertTrue(entered.wait(3));b.start();self.assertTrue(busy.wait(2),'peer never contended on SAME OS lock')
                self.assertEqual(offered,[])
            finally:
                release.set();a.join(timeout=5)
                if b.ident is not None:b.join(timeout=5)
        self.assertFalse(a.is_alive());self.assertFalse(b.is_alive());self.assertEqual(errors,[])
        self.assertEqual(len(applied),1);self.assertEqual(offered,[{'offered':True,'state':'offered'}])

    def test_retained_raw_rows_still_consume_physical_pending_capacity(self):
        owner,_handle=self.arm('a');old=self.scheduler.enqueue(owner,'old','1'*32)
        self.scheduler.offer(old);self.scheduler.activate(old)
        peer,_handle=self.arm('b',True)
        preview=self.recovery.recovery_preview('gpu_owner',self.scheduler.owner_key(owner))
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.scheduler.pending_limit=1
        self.assertEqual(self.scheduler.health()['pending'],0)
        with self.assertRaisesRegex(ValueError,'GPU_QUEUE_FULL'):
            self.scheduler.enqueue(peer,'new','2'*32)
        self.assertEqual(len(self.scheduler._read()['records']),1)


    def test_empty_same_inode_lifetime_is_not_exit_proof(self):
        owner,handle=self.arm('a');handle.close()
        path=self.scheduler.root/'lifetimes'/(self.scheduler.owner_key(owner)+'.lock')
        before_identity=scheduler.file_identity(path);path.write_bytes(b'')
        self.assertEqual(scheduler.file_identity(path),before_identity)
        before=tree(self.scheduler.root)
        preview=self.recovery.recovery_preview('gpu_owner',self.scheduler.owner_key(owner))
        self.assertFalse(preview['eligible'])
        self.assertEqual(tree(self.scheduler.root),before)


    def test_resolved_prior_offer_then_activate_enters_unrelated_prior_still_blocks(self):
        import types
        owned,_finish=owned_cpu_worker(self)
        source=self.gpu_config.PriorSources.source('legacy_render',self.root/'old-journal')
        identity={'source_namespace':source['namespace'],'original_id':'8'*32,'kind':'legacy_render'}
        record={'identity':identity,'state':'prior_work_blocker','evidence_digest':'d'*64,'unknown_reason':'original own worker'}
        self.scheduler.publish_prior([record]);self.gpu_config._STATE['prior']=types.SimpleNamespace(sources=[source],retained={(source['namespace'],identity['original_id']):(owned['process'],owned['reader'])})
        owned['process'].stdin.write(b'exit\n');owned['process'].stdin.flush();owned['process'].wait(timeout=5);owned['reader'].join(timeout=5)
        preview=self.recovery.recovery_preview('gpu_prior',self.scheduler.prior_key(identity));self.assertTrue(preview['eligible'])
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        raw=dict(self.scheduler._read()['prior_work'])
        owner,_handle=self.arm('b',True);ticket=self.scheduler.enqueue(owner,'next','1'*32)
        self.assertTrue(self.scheduler.offer(ticket)['offered']);self.assertTrue(self.scheduler.activate(ticket)['entered'])
        self.assertEqual(self.scheduler._read()['prior_work'],raw)
        self.scheduler.finish(ticket);second=self.scheduler.enqueue(owner,'second','2'*32);self.assertTrue(self.scheduler.offer(second)['offered'])
        other=dict(record,identity=dict(identity,original_id='9'*32),evidence_digest='e'*64)
        self.scheduler.publish_prior([other]);self.assertFalse(self.scheduler.activate(second)['entered'])
        self.assertEqual(self.scheduler._read()['prior_work'][self.scheduler.prior_key(identity)],record)


    def test_recovered_raw_task_keeps_owner_referential_closure_after_real_retirement(self):
        owner,handle=self.arm('a',True)
        ticket=self.scheduler.enqueue(owner,'task','1'*32);self.scheduler.offer(ticket);self.scheduler.activate(ticket)
        with patch.object(self.scheduler,'_write',side_effect=OSError('lost finish ledger commit')):
            with self.assertRaises(OSError):self.scheduler.finish(ticket)
        identity={key:ticket[key] for key in ('scheduler_epoch','family_epoch','worker_epoch','task_id','reservation_nonce')}
        preview=self.recovery.recovery_preview('gpu_task',self.scheduler.task_key(identity));self.assertTrue(preview['eligible'])
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        original=self.scheduler._read();handle.close()
        self.assertTrue(self.scheduler.recover(owner)['exit_proven'])
        for _ in range(2):self.scheduler.health();self.scheduler.recover_all()
        current=self.scheduler._read()
        self.assertEqual(current['records'],original['records'])
        self.assertEqual(current['owners'],original['owners'])
        self.assertIsNotNone(self.scheduler._receipt('owner-'+self.scheduler.owner_key(owner)))
        with self.assertRaises(ValueError):self.scheduler.enqueue(owner,'forbidden','2'*32)
        with self.assertRaisesRegex(ValueError,'RETIRED'):
            self.scheduler.register(owner,scheduler.file_identity(self.scheduler.root/'lifetimes'/(self.scheduler.owner_key(owner)+'.lock')))
        self.assertFalse(self.scheduler.activate(ticket)['entered'])


def owned_cpu_worker(test, hold_drainer=False):
    import os, subprocess, sys, threading
    from s3_test_support import retain_owned
    process=subprocess.Popen([sys.executable,'-u','-c',"import sys; print('READY',flush=True); sys.stdin.readline()"],
                             stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                             env=dict(os.environ,TEMP=r'F:\Temp',TMP=r'F:\Temp',PYTHONDONTWRITEBYTECODE='1'))
    register_reader=retain_owned(test,process)
    ready=threading.Event();finish=threading.Event()
    if not hold_drainer:finish.set()
    def drain():
        try:
            for line in process.stdout:
                if line.strip()==b'READY':ready.set()
            finish.wait(5)
        finally:process.stdout.close()
    reader=threading.Thread(target=drain,name='recovery-test-owned-reader')
    register_reader(reader);test.addCleanup(finish.set);reader.start()
    test.assertTrue(ready.wait(5),'owned CPU fixture did not start')
    return {'process':process,'reader':reader,'deadline':__import__('time').monotonic()+60},finish


class CandidateEvidence(unittest.TestCase):
    def setUp(self):
        from test_candidate_storage import StorageTests
        StorageTests.setUp(self)
        import os
        os.environ[self.tasks.ROOT_ENV]=str(self.root/'candidate')
        self.db=self.tasks.store()
        self.recovery=importlib.import_module(self.tasks.__package__+'.recovery')
        self.identifier='d'*32;self.db.directory(self.identifier).mkdir()
        self.record={'job_id':self.identifier,'kind':'translate','state':'interrupted','producer_epoch':self.tasks.EPOCH}
        self.db.write(self.record)

    def test_original_alive_then_draining_then_waited_exit_with_retained_original(self):
        self.record['state']='running';self.db.write(self.record)
        owned,finish=owned_cpu_worker(self,True)
        owned['recovery_origin']=self.recovery._candidate_origin(self.tasks.EPOCH,self.db,self.record)
        self.tasks.ACTIVE[self.identifier]=owned
        before=tree(self.db.root)
        self.assertFalse(self.recovery.recovery_preview('candidate',self.identifier)['eligible'])
        self.assertEqual(tree(self.db.root),before)
        # A signed terminal label and signed result before actual process exit are not proof.
        self.db.write(dict(self.record,state='verified',exit_code=0))
        journal.atomic(self.db.directory(self.identifier)/'result.json',journal.signed({'success':True},self.db.key))
        self.assertFalse(self.recovery.recovery_preview('candidate',self.identifier)['eligible'])
        self.db.write(self.record)
        owned['process'].stdin.write(b'exit\n');owned['process'].stdin.flush();owned['process'].wait(timeout=5)
        self.assertTrue(owned['reader'].is_alive())
        self.assertFalse(self.recovery.recovery_preview('candidate',self.identifier)['eligible'])
        finish.set();owned['reader'].join(timeout=5);self.assertFalse(owned['reader'].is_alive())
        preview=self.recovery.recovery_preview('candidate',self.identifier)
        self.assertTrue(preview['eligible'],preview)
        before=tree(self.db.root)
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.assertEqual({k:v for k,v in tree(self.db.root).items() if not k.startswith('.recovery/')},before)
        self.assertIsNone(self.tasks._blocker())
        self.tasks.tick()
        self.assertNotIn(self.identifier,self.tasks.ACTIVE,'resolved owned handle must be waited/drained then retired')
        self.assertEqual(self.db.read(self.identifier),self.record)
        self.tasks.shutdown()
        self.assertEqual(self.db.read(self.identifier),self.record)
        assert_open_receipt_preflight(self,self.tasks.__package__,candidate=self.tasks)

    def test_signed_result_without_original_wait_chain_is_unavailable(self):
        self.db.write(dict(self.record,state='running'))
        journal.atomic(self.db.directory(self.identifier)/'result.json',journal.signed({'success':True},self.db.key))
        self.assertFalse(self.recovery.recovery_preview('candidate',self.identifier)['eligible'])
        self.assertIsNotNone(self.tasks._blocker())




    def test_independent_authority_same_journal_cannot_refresh_or_cancel_foreign_record(self):
        self.record['creator']=dict(self.fixture_principal);self.db.write(self.record)
        other=self.fixture_auth.Authority('fixture-local-admin')
        principal=other.authenticate('fixture-local-admin')
        self.assertNotEqual(principal['principal_id'],self.fixture_principal['principal_id'])
        before=self.db.path(self.identifier).read_bytes()
        with patch.object(self.fixture_auth,'AUTHORITY',other),self.fixture_auth.scope(principal),patch.object(self.tasks,'_refresh',side_effect=AssertionError('foreign host reached refresh')),patch.object(self.db,'write',side_effect=AssertionError('foreign host reached write')):
            for fn in (self.tasks.candidate_status,self.tasks.candidate_cancel):
                response=fn(job_id=self.identifier)
                self.assertEqual(response['error'],'JOB_OWNER_MISMATCH')
        self.assertEqual(self.db.path(self.identifier).read_bytes(),before)


    def test_shutdown_directly_with_resolved_running_active_preserves_record_and_reaps(self):
        self.record['state']='running';self.db.write(self.record)
        owned,_finish=owned_cpu_worker(self);owned['recovery_origin']=self.recovery._candidate_origin(self.tasks.EPOCH,self.db,self.record)
        self.tasks.ACTIVE[self.identifier]=owned
        owned['process'].stdin.write(b'exit\n');owned['process'].stdin.flush();owned['process'].wait(timeout=5);owned['reader'].join(timeout=5)
        preview=self.recovery.recovery_preview('candidate',self.identifier);self.assertTrue(preview['eligible'])
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        original=self.db.path(self.identifier).read_bytes()
        self.tasks.shutdown()
        self.assertNotIn(self.identifier,self.tasks.ACTIVE)
        self.assertEqual(self.db.path(self.identifier).read_bytes(),original)
        self.assertFalse(owned['reader'].is_alive());self.assertIsNotNone(owned['process'].returncode)


class SlotEvidence(unittest.TestCase):
    def setUp(self):
        from test_agent_slots import Lifecycle
        Lifecycle.setUp(self)
        import os
        self.recovery=importlib.import_module(self.slots.__package__+'.recovery')
        self.scheduler_module=importlib.import_module(self.slots.__package__+'.gpu_scheduler')
        self.scheduler=self.scheduler_module.Scheduler(self.root/'gpu')
        self.gpu_config=self.slots.gpu_config
        config=self.root/'gpu.json';config.write_text('{"version":1,"shared_gpu_root":""}')
        state={'scheduler':self.scheduler,'raw':str(self.scheduler.root),'path':config,'prior':None}
        self.addCleanup(patch.stopall)
        patch.object(self.gpu_config,'_STATE',state).start()
        patch.dict(os.environ,{self.gpu_config.ENV:str(self.scheduler.root)}).start()
        self.identifier='e'*32
        self.owner={'family_epoch':'a'*32,'worker_epoch':'b'*32}
        self.life=self.scheduler.root/'lifetimes'/(self.scheduler.owner_key(self.owner)+'.lock')
        self.life.write_bytes(b'0')
        self.scheduler.register(self.owner,self.scheduler_module.file_identity(self.life))
        writer=locks.CoordinatorLock(self.db.root)
        self.addCleanup(writer.close)
        binding=self.recovery.slot_ready_binding(self.scheduler,self.owner)
        binding.update(writer_lock_identity=self.scheduler_module.file_identity(self.db.root/'.coordinator-lock'),
                       writer_root_namespace=self.recovery._digest([str(self.db.root),self.scheduler_module.file_identity(self.db.root)]))
        self.record={'slot_id':self.identifier,'slot_of':'old-own-fixture','state':'ownership_unknown','recovery_binding':binding}
        self.db.write(self.record);writer.close()

    def test_whole_slot_requires_worker_exit_and_keeps_source_and_job_dependencies(self):
        worker=importlib.import_module(self.slots.__package__+'.gpu_worker')
        handle=self.life.open('r+b',buffering=0);self.addCleanup(handle.close);worker._lock(handle)
        before=tree(self.db.root)
        self.assertFalse(self.recovery.recovery_preview('slot',self.identifier)['eligible'])
        self.assertEqual(tree(self.db.root),before)
        handle.close()
        preview=self.recovery.recovery_preview('slot',self.identifier)
        self.assertTrue(preview['eligible'],preview)
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.assertEqual(self.db.read(self.identifier),self.record)
        self.assertTrue(self.recovery.resolved(self.db.root,self.db.key,'slot',self.identifier,self.record))
        probe=locks.CoordinatorLock(self.db.root,create=False);probe.close()

    def test_signed_task_terminal_succeeds_while_worker_alive_whole_slot_does_not(self):
        worker=importlib.import_module(self.slots.__package__+'.gpu_worker')
        handle=self.life.open('r+b',buffering=0);self.addCleanup(handle.close);worker._lock(handle)
        job='f'*32;nonce='1'*32
        ticket=self.scheduler.enqueue(self.owner,job,nonce);self.scheduler.offer(ticket);self.scheduler.activate(ticket);self.scheduler.finish(ticket)
        directory=self.db.root/'jobs';directory.mkdir()
        record={'job_id':job,'slot_id':self.identifier,'nonce':nonce,'state':'ownership_unknown'}
        journal.atomic(directory/(job+'.json'),journal.signed(record,self.db.key))
        preview=self.recovery.recovery_preview('slot_job',job)
        self.assertTrue(preview['eligible'],preview)
        self.assertEqual(preview['snapshot']['proof']['scope'],'execution_only')
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.assertFalse(self.recovery.recovery_preview('slot',self.identifier)['eligible'])
        self.assertEqual(journal.verify(journal.read_json(directory/(job+'.json')),self.db.key),record)

    def test_task_parent_initial_freshness_then_heartbeat_replay_and_lineage_invalidation(self):
        job='3'*32;nonce='2'*32
        ticket=self.scheduler.enqueue(self.owner,job,nonce);self.scheduler.offer(ticket);self.scheduler.activate(ticket);self.scheduler.finish(ticket)
        directory=self.db.root/'jobs';directory.mkdir()
        record={'job_id':job,'slot_id':self.identifier,'nonce':nonce,'state':'ownership_unknown'}
        journal.atomic(directory/(job+'.json'),journal.signed(record,self.db.key))
        preview=self.recovery.recovery_preview('slot_job',job);self.assertTrue(preview['eligible'])
        self.record['expires_at']=12;self.db.write(self.record)
        with self.assertRaisesRegex(ValueError,'PREVIEW_STALE'):
            self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        fresh=self.recovery.recovery_preview('slot_job',job);self.assertTrue(fresh['eligible'])
        receipt=self.recovery.recovery_apply(fresh['preview'],fresh['preview_digest'])
        self.record['expires_at']=24;self.db.write(self.record)
        self.assertTrue(self.recovery.resolved(self.db.root,self.db.key,'slot_job',job,record))
        self.assertEqual(self.recovery.recovery_apply(fresh['preview'],fresh['preview_digest']),receipt)
        self.record['host_epoch']='different-immutable-lineage';self.db.write(self.record)
        self.assertFalse(self.recovery.resolved(self.db.root,self.db.key,'slot_job',job,record))
        with self.assertRaisesRegex(ValueError,'PREVIEW_STALE'):
            self.recovery.recovery_apply(fresh['preview'],fresh['preview_digest'])

    def test_old_unarmed_or_replaced_writer_lock_remains_unavailable_without_creation(self):
        self.db.write({key:value for key,value in self.record.items() if key!='recovery_binding'})
        before=tree(self.db.root)
        self.assertFalse(self.recovery.recovery_preview('slot',self.identifier)['eligible'])
        self.assertEqual(tree(self.db.root),before)
        self.db.write(self.record)
        path=self.db.root/'.coordinator-lock';path.rename(self.db.root/'old-lock-retained')
        path.write_bytes(b'0')
        before=tree(self.db.root)
        self.assertFalse(self.recovery.recovery_preview('slot',self.identifier)['eligible'])
        self.assertEqual(tree(self.db.root),before)


    def cached_manager(self):
        import threading,types
        manager=self.slots.Manager.__new__(self.slots.Manager)
        manager.db=self.db;manager.active={};manager.cleanup_tasks={};manager.lock=threading.RLock()
        manager.authority=types.SimpleNamespace(queue=[],lease=None)
        manager.recovery_config_path=self.slots.slot_config.config_path()
        manager.recovery_root_identity=self.scheduler_module.file_identity(self.db.root)
        return manager

    def test_cache_verifies_outside_family_sourcechange_and_failure_clear_positive(self):
        preview=self.recovery.recovery_preview('slot',self.identifier)
        self.assertTrue(preview['eligible'])
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        manager=self.cached_manager()
        original=self.recovery._read_receipt
        def verify(*args):
            self.assertFalse(manager.lock._is_owned(),'receipt IO under family mutex')
            return original(*args)
        with patch.object(self.recovery,'_read_receipt',side_effect=verify):
            manager._refresh_recovery_overlay()
            self.assertTrue(manager._recovery_resolved('slot',self.record))
            self.assertEqual(manager.admission_state()['nonterminal_slots'],())
        changed=dict(self.record,state='closing');self.db.write(changed)
        self.assertFalse(manager._recovery_resolved('slot',changed))
        with patch.object(self.recovery,'_read_receipt',side_effect=ValueError('injected corrupt receipt')):
            manager._refresh_recovery_overlay()
        self.assertEqual(manager.recovery_resolutions,{})
        self.assertFalse(manager._recovery_resolved('slot',self.record))

    def test_slot_dependency_added_after_preview_is_stale_and_cleanup_never_authorized(self):
        preview=self.recovery.recovery_preview('slot',self.identifier)
        self.assertTrue(preview['eligible'])
        directory=self.db.root/'jobs';directory.mkdir()
        sibling={'job_id':'f'*32,'slot_id':self.identifier,'state':'ownership_unknown','nonce':'4'*32,'cleanup_state':'ownership_unknown','cleanup_nonce':'c'}
        journal.atomic(directory/(sibling['job_id']+'.json'),journal.signed(sibling,self.db.key))
        with self.assertRaisesRegex(ValueError,'PREVIEW_STALE'):
            self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.assertEqual(self.db.read(self.identifier),self.record)
        manager=self.cached_manager();manager._refresh_recovery_overlay()
        status=manager.admission_state()
        self.assertIn(sibling['job_id'],status['nonterminal_jobs'])
        self.assertTrue(any('cleanup' in reason for reason in status['recovery_blockers']))


    def owned_manager(self):
        import queue,types
        manager=self.cached_manager()
        manager.root_lease=locks.CoordinatorLock(self.db.root,create=False);self.addCleanup(manager.root_lease.close)
        manager.parent_instance=self.record['slot_of'];manager.config=self.slots.slot_config.read()
        manager.cleanup_queue=queue.Queue(maxsize=4)
        manager.authority=types.SimpleNamespace(shared=None,queue=[],lease=None,enqueue=lambda *args:None,exited=lambda *args:None,close=lambda:None)
        self.addCleanup(patch.stopall);patch.object(self.slots,'MANAGER',manager).start()
        return manager

    def test_live_ready_resolved_task_accepts_next_submit_but_unrelated_job_blocks(self):
        import time
        worker=importlib.import_module(self.slots.__package__+'.gpu_worker')
        life=self.life.open('r+b',buffering=0);self.addCleanup(life.close);worker._lock(life)
        from test_agent_slots import Lifecycle
        Lifecycle._load_jobs_without_native_renderer(self)
        manager=self.owned_manager();owned,_finish=owned_cpu_worker(self);owned.update(phase='ready',stop_at=None)
        manager.active[self.identifier]=owned
        self.record.update(state='ready',slot_owner_principal_id=self.owner_id);self.db.write(self.record)
        job='f'*32;nonce='1'*32;ticket=self.scheduler.enqueue(self.owner,job,nonce);self.scheduler.offer(ticket);self.scheduler.activate(ticket);self.scheduler.finish(ticket)
        old={'job_id':job,'slot_id':self.identifier,'nonce':nonce,'state':'running','principal_id':self.owner_id}
        manager.write_job(old);preview=self.recovery.recovery_preview('slot_job',job);self.assertTrue(preview['eligible'])
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        manager.heartbeat(self.identifier,20,self.owner_id)
        manager._refresh_recovery_overlay()
        self.assertTrue(manager._recovery_resolved('slot_job',old),'heartbeat must not revoke monotonic execution proof')
        original=(self.db.root/'jobs'/(job+'.json')).read_bytes()
        late=manager.job_control(self.identifier,'job_complete',{'job_id':job,'nonce':nonce,'result':{'failed':False,'artifacts':[]}})
        self.assertEqual(late['resolution_state'],'resolved_retained')
        self.assertEqual((self.db.root/'jobs'/(job+'.json')).read_bytes(),original)
        progress=manager.job_control(self.identifier,'job_progress',{'job_id':job,'nonce':nonce,'progress':{'done':1}})
        self.assertFalse(progress['recorded'])
        cancelled=manager.job_control(self.identifier,'job_cancel',{'job_id':job,'principal_id':self.owner_id})
        self.assertEqual(cancelled['resolution_state'],'resolved_retained')
        self.assertEqual((self.db.root/'jobs'/(job+'.json')).read_bytes(),original)
        with self.assertRaisesRegex(ValueError,'RECOVERY_RETAINED'):
            manager.cleanup_job(self.identifier,{'job_id':job,'principal_id':self.owner_id})
        sibling=dict(old,job_id='6'*32,nonce='2'*32);manager.write_job(sibling)
        request={'principal_id':self.owner_id,'operation_key':'blocked-sibling','spec':{'views':[]}}
        with self.assertRaisesRegex(ValueError,'SLOT_JOB_BUSY'):manager.job_control(self.identifier,'job_submit',request)
        manager.write_job(dict(sibling,state='completed'))
        request['operation_key']='next-after-execution-only'
        response=manager.job_control(self.identifier,'job_submit',request)
        self.assertEqual(response['job']['state'],'queued')
        self.assertEqual((self.db.root/'jobs'/(job+'.json')).read_bytes(),original)
        self.assertIsNone(owned['process'].poll(),'task-only resolution retired live owner')
        owned['process'].stdin.write(b'exit\n');owned['process'].stdin.flush();owned['process'].wait(timeout=5);owned['reader'].join(timeout=5)

    def test_apply_ready_active_then_service_shutdown_and_late_close_preserve_retained(self):
        import types
        manager=self.owned_manager();owned,_finish=owned_cpu_worker(self);owned.update(phase='ready',stop_at=None,publishing=False)
        manager.active[self.identifier]=owned
        self.record.update(state='ready',slot_owner_principal_id=self.owner_id,cleanup_requested=True,artifacts_retained=True)
        self.db.write(self.record)
        workspace=self.db.directory(self.identifier);workspace.mkdir(parents=True);artifact=workspace/'keep.bin';artifact.write_bytes(b'original-owned-artifact')
        owned['process'].stdin.write(b'exit\n');owned['process'].stdin.flush();owned['process'].wait(timeout=5);owned['reader'].join(timeout=5)
        preview=self.recovery.recovery_preview('slot',self.identifier);self.assertTrue(preview['eligible'],preview)
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        original=(self.db.records_dir/(self.identifier+'.json')).read_bytes()
        class OnePass:
            count=0;stopped=False
            def wait(self,_timeout):self.count+=1;return self.stopped or self.count>1
            def set(self):self.stopped=True
            def is_set(self):return self.stopped
        manager.stop_event=OnePass();exited=[];manager.authority.exited=lambda identifier:exited.append(identifier)
        manager.thread=manager.cleanup_thread=types.SimpleNamespace(join=lambda **kwargs:None,is_alive=lambda:False)
        with patch.object(self.recovery,'_read_receipt',side_effect=ValueError('injected refresh failure after commit')):
            manager.service()
        self.assertEqual(manager.recovery_resolutions,{})
        self.assertTrue(manager._recovery_covered('slot',self.record),'failed refresh must not authorize source rewriting/deletion')
        self.assertEqual((self.db.records_dir/(self.identifier+'.json')).read_bytes(),original)
        self.assertNotIn(self.identifier,manager.active);self.assertEqual(exited,[self.identifier])
        self.assertTrue(manager.cleanup_queue.empty());self.assertEqual(manager.cleanup_tasks,{})
        with self.assertRaisesRegex(ValueError,'RECOVERY_RETAINED'):
            manager.close_slot(self.identifier,True,'late-cleanup',self.owner_id)
        manager.shutdown()
        self.assertEqual((self.db.records_dir/(self.identifier+'.json')).read_bytes(),original)
        self.assertEqual(artifact.read_bytes(),b'original-owned-artifact')

    def test_global_exitproof_validation_never_runs_with_current_family_mutex(self):
        manager=self.owned_manager();manager.parent_instance='new-own-coordinator'
        worker=importlib.import_module(self.slots.__package__+'.gpu_worker');validate=worker.ExitProof.validate
        def guarded(proof,expected):
            self.assertFalse(manager.lock._is_owned(),'global lifetime proof IO under family mutex')
            return validate(proof,expected)
        with patch.object(worker.ExitProof,'validate',guarded):
            preview=self.recovery.recovery_preview('slot',self.identifier);self.assertTrue(preview['eligible'])
            self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])


    def test_old_refresh_cannot_overwrite_atomic_commit_reference_generation(self):
        import threading
        manager=self.owned_manager();ready=threading.Event();release=threading.Event();errors=[]
        original=self.recovery._read_receipt;published=[];publish=manager._publish_recovery_reference
        def read(*args,**kwargs):
            value=original(*args,**kwargs)
            if threading.current_thread().name=='D-old-refresh' and not ready.is_set():
                self.assertIsNone(value);ready.set()
                if not release.wait(5):raise AssertionError('old refresh barrier timeout')
            return value
        def record(*args):
            self.assertTrue(manager.lock._is_owned(),'retention publication escaped family commit')
            published.append(args);return publish(*args)
        def refresh():
            try:manager._refresh_recovery_overlay()
            except BaseException as exc:errors.append(exc)
        with patch.object(self.recovery,'_read_receipt',side_effect=read),patch.object(manager,'_publish_recovery_reference',side_effect=record):
            preview=self.recovery.recovery_preview('slot',self.identifier);self.assertTrue(preview['eligible'])
            thread=threading.Thread(target=refresh,name='D-old-refresh');thread.start()
            try:
                self.assertTrue(ready.wait(3))
                self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
                self.assertTrue(manager._recovery_resolved('slot',self.record))
            finally:release.set();thread.join(timeout=5)
        self.assertFalse(thread.is_alive());self.assertEqual(errors,[]);self.assertEqual(len(published),1)
        self.assertTrue(manager._recovery_resolved('slot',self.record))
        self.assertTrue(manager._recovery_covered('slot',self.record))


class LegacyEvidence(unittest.TestCase):
    def setUp(self):
        from test_render_job_ownership import OwnershipTests
        OwnershipTests.setUp(self)
        import sys
        self.addCleanup(patch.stopall)
        patch.dict(sys.modules,{self.jobs.__name__:self.jobs}).start()
        self.recovery=importlib.import_module(self.jobs.__package__+'.recovery')
        self.journal=importlib.import_module(self.jobs.__package__+'.candidate_store')

    def test_actual_launch_prebinding_original_wait_and_unsigned_old_record_denial(self):
        import subprocess,sys
        from s3_test_support import retain_owned
        identifier='7'*16;directory=self.jobs.JOB_ROOT/identifier;directory.mkdir()
        marker=directory/'owned-exit'
        script="import pathlib,sys,time; p=pathlib.Path(sys.argv[1]); " + "exec('while not p.exists():\\n time.sleep(.01)')"
        record={'job_id':identifier,'status':'queued','creator':self.jobs.client_context.snapshot(),
                'log_path':str(directory/'worker.log'),'command':[sys.executable,'-u','-c',script,str(marker)]}
        self.jobs._create_record(record)
        self.assertFalse(self.recovery.recovery_preview('legacy_render',identifier)['eligible'])
        original=subprocess.Popen
        def launch(*args,**kwargs):
            process=original(*args,**kwargs);retain_owned(self,process);return process
        with patch.object(self.jobs.subprocess,'Popen',side_effect=launch):
            self.jobs._launch(record)
        process=self.jobs.ACTIVE[identifier]
        self.assertIsNone(process.poll())
        self.assertFalse(self.recovery.recovery_preview('legacy_render',identifier)['eligible'])
        marker.write_bytes(b'exit');process.wait(timeout=5)
        self.assertEqual(process.returncode,0)
        preview=self.recovery.recovery_preview('legacy_render',identifier)
        self.assertTrue(preview['eligible'],preview)
        before=tree(self.jobs.JOB_ROOT)
        receipt=self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.jobs.RECOVERY_ORIGINALS.pop(identifier)
        self.assertEqual(self.recovery.recovery_apply(preview['preview'],preview['preview_digest']),receipt)
        self.assertEqual({k:v for k,v in tree(self.jobs.JOB_ROOT).items() if not k.startswith('.recovery/')},before)
        self.assertIsNone(self.jobs._admission_blocker())
        assert_open_receipt_preflight(self,self.jobs.__package__,legacy=self.jobs)


    def launch_snapshot_fixture(self, data=b'owned-original-snapshot'):
        import subprocess,sys
        from s3_test_support import retain_owned
        identifier='4'*16;directory=self.jobs.JOB_ROOT/identifier;directory.mkdir()
        marker=directory/'owned-exit';snapshot=directory/'scene.blend';snapshot.write_bytes(data)
        script="import pathlib,sys,time; p=pathlib.Path(sys.argv[1]); exec('while not p.exists():\\n time.sleep(.01)')"
        record={'job_id':identifier,'status':'queued','creator':self.jobs.client_context.snapshot(),'snapshot':str(snapshot),
                'log_path':str(directory/'worker.log'),'command':[sys.executable,'-u','-c',script,str(marker)]}
        self.jobs._create_record(record);original=subprocess.Popen
        def launch(*args,**kwargs):
            process=original(*args,**kwargs);retain_owned(self,process);return process
        with patch.object(self.jobs.subprocess,'Popen',side_effect=launch):self.jobs._launch(record)
        return identifier,record,marker,snapshot

    def test_actual_launch_origin_rejects_changed_command_path_content_and_creator(self):
        import copy
        identifier,record,marker,snapshot=self.launch_snapshot_fixture()
        process=self.jobs.ACTIVE[identifier];marker.write_bytes(b'exit');process.wait(timeout=5)
        original=copy.deepcopy(record);content=snapshot.read_bytes()
        with self.assertRaisesRegex(ValueError,'LEGACY_RECORD_INVALID: creator identity'):
            self.jobs._write_record(dict(record,creator={'principal_id':'forged'}))
        for changed in (dict(original,command=['changed-command']),):
            changed['record_generation']=self.jobs._read_record(identifier)['record_generation'];self.jobs._write_record(changed)
            self.assertFalse(self.recovery.recovery_preview('legacy_render',identifier)['eligible'])
            original['record_generation']=self.jobs._read_record(identifier)['record_generation'];self.jobs._write_record(original)
        snapshot.write_bytes(b'changed-content')
        self.assertFalse(self.recovery.recovery_preview('legacy_render',identifier)['eligible'])
        snapshot.write_bytes(content)
        preview=self.recovery.recovery_preview('legacy_render',identifier);self.assertTrue(preview['eligible'])
        self.jobs._write_record(dict(self.jobs._read_record(identifier),command=['late-changed-command']))
        with self.assertRaisesRegex(ValueError,'PREVIEW_STALE'):
            self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])

    def test_oversized_snapshot_preserves_baseline_launch_without_partial_recovery_binding(self):
        with patch.object(self.recovery,'MAX_HASH_BYTES',8):
            identifier,record,marker,snapshot=self.launch_snapshot_fixture(b'too-large-for-injected-bound')
            process=self.jobs.ACTIVE[identifier]
            self.assertIsNone(process.poll())
            self.assertNotIn(identifier,self.jobs.RECOVERY_ORIGINALS)
            self.assertFalse(self.recovery.recovery_preview('legacy_render',identifier)['eligible'])
        marker.write_bytes(b'exit');process.wait(timeout=5)
        final=self.jobs._refresh(self.jobs._read_record(identifier))
        self.assertIn(final['status'],self.jobs.TERMINAL)
        self.assertIsNone(self.jobs._admission_blocker())

    def test_revocation_during_origin_hash_denies_before_log_or_popen(self):
        import sys
        identifier='5'*16;directory=self.jobs.JOB_ROOT/identifier;directory.mkdir()
        snapshot=directory/'scene.blend';snapshot.write_bytes(b'owned-snapshot')
        record={'job_id':identifier,'status':'queued','creator':self.jobs.client_context.snapshot(),'snapshot':str(snapshot),
                'log_path':str(directory/'worker.log'),'command':[sys.executable,'-c','pass']}
        self.jobs._create_record(record);original=self.jobs._recovery_arm
        def hash_then_revoke(row):
            result=original(row);self.fixture_auth.AUTHORITY.revoke(self.fixture_principal['principal_id']);return result
        with patch.object(self.jobs,'_recovery_arm',side_effect=hash_then_revoke),patch.object(self.jobs.subprocess,'Popen',side_effect=AssertionError('revoked creator reached Popen')):
            result=self.jobs._launch(record)
        self.assertEqual(result['status'],'cancelled');self.assertEqual(result['effects'],'none')
        self.assertFalse((directory/'worker.log').exists())

    def public_fixture(self):
        import types
        self.jobs.bpy=types.SimpleNamespace(context=types.SimpleNamespace(scene=types.SimpleNamespace(frame_current=1)),
            data=types.SimpleNamespace(filepath=''),app=types.SimpleNamespace(binary_path='owned-blender'),
            ops=types.SimpleNamespace(wm=types.SimpleNamespace(save_as_mainfile=lambda **kw:Path(kw['filepath']).write_bytes(b'own-snapshot'))))

    def test_public_render_export_actual16_signed_creation_precedes_queue_or_start(self):
        self.public_fixture()
        for export in (False,True):
            for queued in (False,True):
                with self.subTest(export=export,queued=queued):
                    self.jobs.JOB_ROOT=Path(self.tmp.name)/('producer-'+str(export)+str(queued));self.jobs.JOB_ROOT.mkdir()
                    events=[];atomic=self.journal.atomic
                    def written(path,payload):
                        self.assertTrue((self.jobs.JOB_ROOT/'.recovery-key').is_file())
                        events.append(Path(path).name);return atomic(path,payload)
                    def start(row):
                        self.assertEqual(events,['job.json','job.v2.json'])
                        self.assertEqual(self.jobs._read_record(row['job_id']),row)
                        self.assertFalse(self.recovery.recovery_preview('legacy_render',row['job_id'])['eligible'])
                        return row
                    with patch.object(self.jobs.worker_admission,'blocker',return_value=None),patch.object(self.jobs,'_running_job',return_value={'job_id':'prior'} if queued else None),patch.object(self.jobs,'_schedule_queue_timer'),patch.object(self.jobs,'_launch',side_effect=start) as launch,patch.object(self.journal,'atomic',side_effect=written):
                        result=(self.jobs.submit_export_job if export else self.jobs.submit_render_job)(queue=queued)
                    identifier=result['job']['job_id'];self.assertRegex(identifier,r'^[0-9a-f]{16}$')
                    self.assertEqual(events,['job.json','job.v2.json']);self.assertEqual(launch.call_count,0 if queued else 1)
                    row=self.jobs._read_record(identifier);command=row['command']
                    self.assertEqual(command[1:6],['--background','--factory-startup','--disable-autoexec','--python-exit-code','1'])
                    self.assertEqual(command[6],row['snapshot'])
                    marker=self.journal.read_json(self.jobs._record_path(identifier));self.assertEqual(marker['status'],'running_unattached')
                    self.assertNotIn('exit_code',marker)

    def test_partial_creation_missing_or_invalid_sidecar_never_launches_or_upgrades(self):
        self.public_fixture();atomic=self.journal.atomic
        for fault in ('job.json','job.v2.json'):
            with self.subTest(fault=fault):
                self.jobs.JOB_ROOT=Path(self.tmp.name)/fault;self.jobs.JOB_ROOT.mkdir()
                def written(path,payload):
                    if Path(path).name==fault:raise OSError('creation boundary fault')
                    return atomic(path,payload)
                with patch.object(self.jobs.worker_admission,'blocker',return_value=None),patch.object(self.journal,'atomic',side_effect=written),patch.object(self.jobs,'_launch',side_effect=AssertionError('partial producer launched')):
                    with self.assertRaisesRegex(OSError,'boundary'):self.jobs.submit_render_job()
                directories=[p for p in self.jobs.JOB_ROOT.iterdir() if p.is_dir()];self.assertEqual(len(directories),1)
                identifier=directories[0].name
                if fault=='job.v2.json':
                    with self.assertRaisesRegex(ValueError,'LEGACY_RECORD_UNAVAILABLE'):self.jobs._read_record(identifier)
                    with self.assertRaisesRegex(ValueError,'LEGACY_RECORD_EXISTS'):self.jobs._create_record({'job_id':identifier,'creator':self.jobs.client_context.snapshot()})
                    self.jobs._sidecar_path(identifier).write_text('{}')
                    with self.assertRaisesRegex(ValueError,'LEGACY_RECORD_UNAVAILABLE'):self.jobs._read_record(identifier)
                else:self.assertIsNone(self.jobs._read_record(identifier))
        old=self.jobs.JOB_ROOT/('e'*16)
        old.mkdir();(old/'job.json').write_text('{"job_id":"'+old.name+'","status":"running"}')
        before=tree(old);self.assertFalse(self.recovery.recovery_preview('legacy_render',old.name)['eligible'])
        with self.assertRaisesRegex(ValueError,'LEGACY_UNBOUND'):self.jobs._launch(self.jobs._read_record(old.name))
        self.assertEqual(tree(old),before)

    def test_foreign_writer_inventory_readonly_and_compat_edits_never_authority(self):
        import json
        identifier='c'*16;directory=self.jobs.JOB_ROOT/identifier;directory.mkdir()
        row={'job_id':identifier,'status':'queued','creator':self.jobs.client_context.snapshot(),'command':[]}
        self.jobs._create_record(row);before=self.jobs._sidecar_path(identifier).read_bytes()
        marker=json.loads(self.jobs._record_path(identifier).read_text());marker.update(progress={'percent':80},status='running_unattached')
        self.jobs._record_path(identifier).write_text(json.dumps(marker))
        self.assertEqual(self.jobs._read_record(identifier),row)
        original=self.fixture_auth.AUTHORITY
        try:
            self.fixture_auth.AUTHORITY=self.fixture_auth.Authority('same-secret')
            with patch.object(self.jobs.subprocess,'Popen',side_effect=AssertionError('foreign launched')):
                self.assertIsNone(self.jobs._start_next_queued())
                self.assertEqual(self.jobs._refresh(row),row)
                with self.assertRaises(ValueError):self.jobs.cancel_render_job(identifier)
            self.assertEqual(self.jobs._sidecar_path(identifier).read_bytes(),before)
        finally:self.fixture_auth.AUTHORITY=original

    def test_lost_launch_commit_keeps_original_active_and_resolved_queue_cannot_restart(self):
        import subprocess,sys
        from s3_test_support import retain_owned
        identifier='d'*16;directory=self.jobs.JOB_ROOT/identifier;directory.mkdir()
        marker=directory/'exit';script="import pathlib,sys,time; p=pathlib.Path(sys.argv[1]); exec('while not p.exists():\\n time.sleep(.01)')"
        row={'job_id':identifier,'status':'queued','creator':self.jobs.client_context.snapshot(),
            'command':[sys.executable,'-u','-c',script,str(marker)],'log_path':str(directory/'worker.log')}
        self.jobs._create_record(row);original=subprocess.Popen
        def launch(*args,**kwargs):
            process=original(*args,**kwargs);retain_owned(self,process);return process
        with patch.object(self.jobs.subprocess,'Popen',side_effect=launch),patch.object(self.jobs,'_write_record',side_effect=OSError('lost running commit')):
            with self.assertRaisesRegex(OSError,'lost running'):self.jobs._launch(row)
        process=self.jobs.ACTIVE[identifier];raw=self.jobs._read_record(identifier);self.assertEqual(raw['status'],'queued')
        with patch.object(self.jobs.subprocess,'Popen',side_effect=AssertionError('duplicate original entry')):
            with self.assertRaisesRegex(ValueError,'UNSETTLED'):self.jobs._launch(raw)
        marker.write_bytes(b'exit');process.wait(timeout=5)
        preview=self.recovery.recovery_preview('legacy_render',identifier);self.assertTrue(preview['eligible'],preview)
        self.recovery.recovery_apply(preview['preview'],preview['preview_digest']);before=tree(directory)
        with patch.object(self.jobs.subprocess,'Popen',side_effect=AssertionError('resolved queue restarted')):
            self.assertEqual(self.jobs._queued_records(),[]);self.assertIsNone(self.jobs._start_next_queued())
            self.assertEqual(self.jobs._launch(raw),raw)
            self.assertFalse(self.jobs.cancel_render_job(identifier)['cancelled'])
        self.assertEqual(tree(directory),before)
        self.assertEqual(self.journal.read_json(self.jobs._record_path(identifier))['status'],'running_unattached')

    def test_canonical_prior_inventory_uses_explicit_root_sidecar_and_bounds(self):
        import types
        config=importlib.import_module(self.jobs.__package__+'.gpu_config')
        identifier='b'*16;directory=self.jobs.JOB_ROOT/identifier;directory.mkdir()
        row={'job_id':identifier,'status':'queued','creator':self.jobs.client_context.snapshot(),'command':[]}
        self.jobs._create_record(row)
        sources=config.PriorSources(Path(self.tmp.name),render_module=self.jobs,
            candidate_module=types.SimpleNamespace(_STORE=types.SimpleNamespace(root=Path(self.tmp.name)/'absent-candidates'),ACTIVE={}),
            comfy_module=types.SimpleNamespace(_owned_prompt_state=lambda:Path(self.tmp.name)/'absent-prompts.json'))
        sources.sources=[sources.source('legacy_render',self.jobs.JOB_ROOT)]
        first=sources.snapshot();self.assertTrue(first['complete'],first)
        identity=first['identified_records'][0]['identity'];self.assertEqual(identity['original_id'],identifier)
        raw_marker=self.jobs._record_path(identifier).read_bytes()
        self.jobs._write_record(dict(row,status='completed'))
        second=sources.snapshot();self.assertTrue(second['complete']);self.assertEqual(second['identified_records'],[])
        self.assertEqual(self.jobs._record_path(identifier).read_bytes(),raw_marker)
        with patch.object(sources,'SOURCE_BYTES',32):
            bounded=sources.snapshot();self.assertFalse(bounded['complete'])
            self.assertEqual(bounded['identified_records'][0]['identity'],identity)
        self.jobs._sidecar_path(identifier).unlink()  # Owned fault fixture only; marker must continue blocking.
        missing=sources.snapshot();self.assertFalse(missing['complete'])
        self.assertEqual(missing['identified_records'][0]['identity'],identity)

    def test_first_inventory_sidecar_without_marker_is_incomplete_and_published_prior_survives(self):
        import types
        config=importlib.import_module(self.jobs.__package__+'.gpu_config')
        scheduler_module=importlib.import_module(self.jobs.__package__+'.gpu_scheduler')
        identifier='9'*16;directory=self.jobs.JOB_ROOT/identifier;directory.mkdir()
        row={'job_id':identifier,'status':'queued','creator':self.jobs.client_context.snapshot(),'command':[]}
        self.jobs._create_record(row)
        def inventory():
            reader=config.PriorSources(Path(self.tmp.name),render_module=self.jobs,
                candidate_module=types.SimpleNamespace(_STORE=types.SimpleNamespace(root=Path(self.tmp.name)/'absent-candidates'),ACTIVE={}),
                comfy_module=types.SimpleNamespace(_owned_prompt_state=lambda:Path(self.tmp.name)/'absent-prompts.json'))
            reader.sources=[reader.source('legacy_render',self.jobs.JOB_ROOT)]
            return reader.snapshot()
        scheduler=scheduler_module.Scheduler(Path(self.tmp.name)/'shared-gpu')
        first=inventory();self.assertTrue(first['complete']);scheduler.publish_prior(first['identified_records'])
        original=scheduler.prior_records();self.assertEqual(len(original),1)
        marker=self.jobs._record_path(identifier);key=self.jobs.JOB_ROOT/'.recovery-key'
        marker_bytes=marker.read_bytes();key_bytes=key.read_bytes();sidecar=self.jobs._sidecar_path(identifier).read_bytes()
        marker.unlink()  # Exact owned fault fixture; first new reader must not silently skip the sidecar.
        missing=inventory();self.assertFalse(missing['complete']);self.assertEqual(len(missing['identified_records']),1)
        self.assertEqual(missing['identified_records'][0]['identity'],original[0]['identity'])
        self.assertFalse(marker.exists());scheduler.publish_prior(missing['identified_records'])
        self.assertEqual(scheduler.prior_records(),original)
        marker.write_bytes(b'{broken marker')
        self.assertFalse(inventory()['complete']);self.assertEqual(scheduler.prior_records(),original)
        marker.write_bytes(marker_bytes);key.write_bytes(b'x'*32)
        self.assertFalse(inventory()['complete']);self.assertEqual(scheduler.prior_records(),original)
        key.write_bytes(key_bytes);self.assertTrue(inventory()['complete'])
        self.assertEqual(self.jobs._sidecar_path(identifier).read_bytes(),sidecar)

    def test_oversized_original_old_epoch_timeout_reaps_without_journal_authority(self):
        with patch.object(self.recovery,'MAX_HASH_BYTES',8):
            identifier,row,marker,snapshot=self.launch_snapshot_fixture(b'oversized-owned-fixture')
        process=self.jobs.ACTIVE[identifier];self.assertNotIn(identifier,self.jobs.RECOVERY_ORIGINALS)
        current=self.jobs._read_record(identifier);current['deadline']=1;self.jobs._write_record(current)
        before=tree(self.jobs.JOB_ROOT);original=self.fixture_auth.AUTHORITY
        self.fixture_auth.AUTHORITY=self.fixture_auth.Authority('replacement')
        try:
            with patch.object(process,'wait',wraps=process.wait) as waited:
                result=self.jobs._refresh(self.jobs._read_record(identifier))
                self.assertTrue(waited.called)
            self.assertEqual(result,current);self.assertIsNotNone(process.returncode)
            self.assertIs(self.jobs.ACTIVE[identifier],process)
            self.assertEqual(tree(self.jobs.JOB_ROOT),before)
            with self.fixture_auth.scope(self.fixture_auth.AUTHORITY.authenticate('replacement')):
                self.assertFalse(self.recovery.recovery_preview('legacy_render',identifier)['eligible'])
        finally:self.fixture_auth.AUTHORITY=original

    def test_revoked_original_and_replaced_authority_maintain_only_retained_original(self):
        identifier,row,marker,snapshot=self.launch_snapshot_fixture()
        process=self.jobs.ACTIVE[identifier];marker.write_bytes(b'exit');process.wait(timeout=5)
        original=self.fixture_auth.AUTHORITY;original.revoke(self.fixture_principal['principal_id'])
        self.fixture_auth.AUTHORITY=self.fixture_auth.Authority('replacement')
        try:
            final=self.jobs._refresh(self.jobs._read_record(identifier));self.assertEqual(final['status'],'completed')
            self.assertEqual(final['writer_host_epoch'],original.host_epoch)
            compat=self.journal.read_json(self.jobs._record_path(identifier));self.assertEqual(compat['status'],'completed');self.assertEqual(compat['exit_code'],0)
        finally:self.fixture_auth.AUTHORITY=original


class RegistryGuards(unittest.TestCase):
    def setUp(self):
        from test_agent_slots import Lifecycle
        Lifecycle.setUp(self)
        import ast, json, time, traceback, types
        from contextlib import nullcontext
        package=self.slots.__package__.rsplit('.',1)[0]
        self.guard=importlib.import_module(package+'.authority_guard')
        self.recovery=importlib.import_module(self.slots.__package__+'.recovery')
        self.effects=[];self.logs=[]
        source=ast.parse((_ROOT/'__init__.py').read_text())
        nodes=[node for node in source.body if isinstance(node,ast.FunctionDef) and node.name in {'call_tool','_text','_log_operation'}]
        self.ns={'nullcontext':nullcontext,'authority_guard':self.guard,'json':json,'time':time,'traceback':traceback,
                 'ToolError':type('ToolError',(Exception,),{}),'schema':types.SimpleNamespace(validate=lambda *args:[]),
                 'CONTRACT_TOOLS':set(),'contract':types.SimpleNamespace(_error=lambda code,*args:{'isError':True,'code':code}),
                 'TOOLS':{},'operations':types.SimpleNamespace(record_operation=lambda name,*args,**kwargs:self.logs.append(name)),'slots':self.slots}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'actual_D_registry','exec'),self.ns)
        self.addCleanup(patch.stopall)
        patch.object(self.slots,'INITIALIZATION_ERROR','fixture prior failure').start()
        patch.object(self.slots,'initialize',side_effect=AssertionError('preview initialized manager')).start()
        patch.object(self.slots.gpu_config,'require',side_effect=AssertionError('preview bootstrapped GPU')).start()

    def invoke(self,name,outcome):
        def handler(**kwargs):
            self.effects.append(name)
            if isinstance(outcome,Exception):raise outcome
            return outcome
        self.ns['TOOLS']={name:{'fn':handler,'inputSchema':{}}}
        return self.ns['call_tool'](name,{})

    def test_preview_all_result_paths_never_bootstrap_or_disk_log_apply_logs(self):
        for outcome in ({'eligible':True},{'eligible':False},ValueError('EVIDENCE_UNAVAILABLE'),RuntimeError('fixture failure')):
            result=self.invoke('recovery_preview',outcome)
            self.assertEqual(self.logs,[])
        self.invoke('recovery_apply',{'receipt':'fixture'})
        self.assertEqual(self.logs,['recovery_apply'])
        self.assertEqual(len(self.effects),5)

    def test_reader_writer_scoped_revoked_and_child_cannot_recover(self):
        auth=self.fixture_auth.AUTHORITY
        for role in ('reader','writer'):
            issued=auth.grant(role);principal=auth.authenticate(issued['credential'],auth.host_epoch)
            with self.fixture_auth.scope(principal):
                result=self.invoke('recovery_preview',{})
                self.assertTrue(result['isError'])
        issued=auth._insert('admin',scope='fixture-slot')
        principal=auth._public(auth._rows[issued['principal_id']])
        with self.fixture_auth.scope(principal):
            self.assertTrue(self.invoke('recovery_preview',{})['isError'])
            with self.assertRaisesRegex(ValueError,'RECOVERY_ADMIN_REQUIRED'):
                self.recovery._admin()
        issued=auth.grant('admin');principal=auth.authenticate(issued['credential'],auth.host_epoch);auth.revoke(principal['principal_id'])
        with self.fixture_auth.scope(principal):
            self.assertTrue(self.invoke('recovery_preview',{})['isError'])
        with patch.object(self.slots,'CHILD',{'slot_id':'fixture'}):
            self.assertTrue(self.invoke('recovery_preview',{})['isError'])
        self.assertEqual(self.effects,[])
        self.assertEqual(self.logs,[])

    def test_revocation_after_preview_before_local_commit_never_writes_receipt(self):
        from contextlib import contextmanager
        identifier='c'*32;self.db.directory(identifier).mkdir(parents=True)
        source=self.db.directory(identifier)/'job.json'
        journal.atomic(source,journal.signed({'job_id':identifier,'state':'interrupted'},self.db.key))
        binding=self.recovery.Binding('slot_job',identifier,self.db.root,self.db.key,source,
                                      lambda:{'type':'retained_original_exit','exit_code':0})
        with patch.object(self.recovery,'_resolve',return_value=binding):
            preview=self.recovery.recovery_preview('slot_job',identifier)
            original=self.recovery._recovery_lock
            @contextmanager
            def revoke(directory):
                self.fixture_auth.AUTHORITY.revoke(self.fixture_principal['principal_id'])
                with original(directory):yield
            with patch.object(self.recovery,'_recovery_lock',side_effect=revoke):
                with self.assertRaisesRegex(ValueError,'CREDENTIAL_REVOKED'):
                    self.recovery.recovery_apply(preview['preview'],preview['preview_digest'])
        self.assertFalse((self.db.root/'.recovery'/'receipts').exists() and any((self.db.root/'.recovery'/'receipts').iterdir()))


_ROOT=Path(__file__).resolve().parents[1]/'addon/blender_ai_bridge/tools'
if __name__=='__main__':unittest.main()
