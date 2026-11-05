"""Actual shared dispatch and trusted batch wrapper gates, CPU doubles only."""
import ast
from contextlib import nullcontext
import json
from pathlib import Path
import threading
import time
import traceback
import types
import unittest
from unittest.mock import patch
from test_agent_slots import Lifecycle

_ROOT=Path(__file__).resolve().parents[1]/'addon/blender_ai_bridge/tools'
_fixture_setup=Lifecycle.setUp
del Lifecycle


class Dispatch(unittest.TestCase):
    def setUp(self):
        _fixture_setup(self)
        self.slots.gpu_config._STATE={'test':True}
        self.addCleanup(setattr,self.slots.gpu_config,'_STATE',None)
        self.effects=[]
    def invoke(self,name,shared,authority=None):
        source=ast.parse((_ROOT/'__init__.py').read_text())
        nodes=[n for n in source.body if isinstance(n,ast.FunctionDef) and n.name in {'call_tool','_text'}]
        from s3_test_support import WRAPPING_AUTHORITY
        namespace={'nullcontext':nullcontext,'authority_guard':authority or WRAPPING_AUTHORITY,'__package__':self.slots.__package__,'json':json,'time':time,'traceback':traceback,
            'ToolError':type('ToolError',(Exception,),{}),'schema':types.SimpleNamespace(validate=lambda *a:[]),
            'CONTRACT_TOOLS':set(),'contract':types.SimpleNamespace(_error=lambda code,*args:{'isError':True,'code':code}),
            'TOOLS':{name:{'fn':lambda **kw:self.effects.append(name),'inputSchema':{}}},'_log_operation':lambda *a:None,
            'slots':types.SimpleNamespace(initialize=lambda:None,admission=self.slots.admission)}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'actual_registry','exec'),namespace)
        with patch.object(self.slots.gpu_config,'require',side_effect=shared if isinstance(shared,Exception) else None,return_value=shared):
            return namespace['call_tool'](name,{})
    def test_shared_unintegrated_async_comfy_raw_unknown_never_reach_handler(self):
        for name in ('execute_bpy_script','submit_render_job','submit_export_job','comfy_queue','submit_comfy_workflow','analyze_reference','unknown_future_tool'):
            result=self.invoke(name,{'enabled':True})
            self.assertEqual(result['code'],'MANAGED_TOOL_FORBIDDEN',name)
        self.assertEqual(self.effects,[])
    def test_config_failure_denies_effects_and_default_disabled_preserves_baseline(self):
        result=self.invoke('execute_bpy_script',ValueError('GPU_ADMISSION_BLOCKED: config invalid'))
        self.assertEqual(result['code'],'GPU_ADMISSION_BLOCKED');self.assertEqual(self.effects,[])
        self.invoke('execute_bpy_script',None);self.assertEqual(self.effects,['execute_bpy_script'])
    def test_shared_master_new_authority_and_typed_cpu_routes_never_grant_gpu_or_enter_child(self):
        names=('observe_write_context','write_lease_acquire','write_lease_renew','write_lease_release','write_lease_status',
               'place_camera','create_scene','switch_scene','move_groups')
        with patch.object(self.slots.gpu_config,'require',return_value={'enabled':True}), \
             patch.object(self.slots.heavy_admission,'claim',side_effect=AssertionError('CPU route requested GPU grant')):
            for name in names:
                with self.subTest(root=name),self.slots.admission(name):pass
            with patch.object(self.slots,'CHILD',{'slot_id':'child'}):
                for name in names:
                    with self.subTest(child=name),self.assertRaisesRegex(ValueError,'MANAGED_TOOL_FORBIDDEN'):
                        with self.slots.admission(name):self.fail('master route entered child')

    def test_shared_viewport_state_reader_reaches_root_handler_without_lease_or_gpu(self):
        import importlib
        parent=self.slots.__package__.rsplit('.',1)[0]
        guard=importlib.import_module(parent+'.authority_guard')
        reader=self.fixture_auth.AUTHORITY.authenticate(self.fixture_auth.AUTHORITY.grant('reader')['credential'])
        policy=self.slots.slot_policy
        self.assertEqual(policy.classify('viewport_state'),'cpu_sync')
        self.assertEqual(policy.classify('viewport_state',child=True),'forbidden')
        self.assertEqual(policy.GPU,{'render_viewport','render_scene_image','capture_views'})
        declaration=guard.effect_manifest.authorize('viewport_state',reader)
        self.assertEqual(declaration['effects'],('live_read',))
        self.assertFalse(guard.effect_manifest.requires_lease(declaration))
        with self.fixture_auth.scope(reader),patch.object(guard.write_leases,'MANAGER',None), \
             patch.object(self.slots.heavy_admission,'claim',side_effect=AssertionError('metadata entered GPU admission')), \
             patch.object(self.slots.gpu_config,'local_authority',side_effect=AssertionError('metadata requested GPU authority')):
            result=self.invoke('viewport_state',{'enabled':True},authority=guard)
            self.assertFalse(result['isError']);self.assertEqual(self.effects,['viewport_state'])
            with patch.object(self.slots,'CHILD',{'slot_id':'child'}):
                result=self.invoke('viewport_state',{'enabled':True},authority=guard)
                self.assertEqual(result['code'],'MANAGED_TOOL_FORBIDDEN')
        self.assertEqual(self.effects,['viewport_state'])
        with patch.object(self.slots.gpu_config,'require',return_value={'enabled':True}):
            for name in ('viewport_frame','unknown_future_tool'):
                for child in (False,True):
                    with self.subTest(name=name,child=child):
                        self.assertEqual(policy.classify(name,child=child),'forbidden')
                        with patch.object(self.slots,'CHILD',{'slot_id':'child'} if child else None),self.assertRaisesRegex(ValueError,'MANAGED_TOOL_FORBIDDEN'):
                            with self.slots.admission(name):self.fail('forbidden route entered handler')

    def test_shared_known_cpu_route_remains_callable(self):
        self.invoke('scene_overview',{'enabled':True});self.assertEqual(self.effects,['scene_overview'])
    def shared_manager(self, grant):
        import copy
        manager=self.slots.Manager.__new__(self.slots.Manager)
        manager.lock=threading.RLock()
        records={'job':{'job_id':'job','slot_id':'slot','state':'queued','client_key':'owner','principal_id':self.owner_id,'nonce':'nonce','cancel_requested':False}}
        manager.read_job=lambda key:copy.deepcopy(records[key])
        manager.write_job=lambda value:records.__setitem__(value['job_id'],copy.deepcopy(value))
        manager.public_job=lambda value:copy.deepcopy(value)
        manager.active={'slot':object()}
        def cancel(ticket):
            self.assertFalse(manager.lock._is_owned())
            return {'state':'cancelled'}
        manager.authority=types.SimpleNamespace(epoch='epoch',retired=set(),capabilities={'slot':'private'},
            shared_owners={'slot':{'family_epoch':'family','worker_epoch':'worker'}},shared=types.SimpleNamespace(cancel=cancel),
            grant=lambda *args:grant(manager,records),withdraw=lambda *args:{'cancelled':True,'running':False})
        return manager,records
    def manager_call(self,manager):
        package=__import__('sys').modules[self.slots.__package__]
        module=types.ModuleType(self.slots.__package__+'.slot_jobs');module.TERMINAL={'completed','cancelled','failed','crashed'}
        with patch.dict(__import__('sys').modules,{module.__name__:module}),patch.object(package,'slot_jobs',module,create=True):
            return manager.shared_job_control('slot','job_grant',{'job_id':'job','nonce':'nonce'})
    def test_manager_expired_global_offer_becomes_terminal_job(self):
        manager,records=self.shared_manager(lambda *args:{'granted':False,'terminal':'cancelled'})
        result=self.manager_call(manager)
        self.assertEqual(result['job']['state'],'cancelled');self.assertEqual(records['job']['gpu_phase'],'terminal')
    def test_retire_between_authority_grant_and_manager_reconcile_never_resurrects_job(self):
        def grant(manager,records):
            records['job']['state']='crashed'
            manager.active.clear();manager.authority.capabilities.clear();manager.authority.retired.add('slot')
            manager.authority.shared_owners.clear()
            return {'granted':True,'execution':{'private':'cap'}}
        manager,records=self.shared_manager(grant)
        result=self.manager_call(manager)
        self.assertFalse(result['granted']);self.assertEqual(result['job']['state'],'crashed')
        self.assertEqual(records['job']['state'],'crashed')
    def test_generation_changed_during_publication_rejects_old_delivery(self):
        def grant(manager,records):
            records['job']['gpu_generation']+=1
            return {'granted':True,'execution':{'private':'cap'}}
        manager,records=self.shared_manager(grant)
        self.assertFalse(self.manager_call(manager)['granted'])
        self.assertEqual(records['job']['state'],'queued')

    def test_cancel_generation_interleave_reconciles_global_terminal_without_killing_worker_poll(self):
        """Cancel removes the local ticket before a newer generation grants it."""
        import importlib
        from test_shared_gpu_process import Owned
        package_name=self.slots.__package__
        package=__import__('sys').modules[package_name]
        scheduler_module=importlib.import_module(package_name+'.gpu_scheduler')
        scheduler=scheduler_module.Scheduler(self.root/'cancel-race-gpu')
        child=Owned(scheduler.root,'cancel-race-family',self.root/'cancel-race-owner')
        self.addCleanup(child.close)
        slot_id='b'*32;job_id='c'*32;nonce='d'*32
        authority=self.slots.heavy_admission.Authority.local()
        authority.capabilities[slot_id]='private-control'
        authority.configure_shared(scheduler,{'family_epoch':'coordinator','worker_epoch':'coordinator'})
        authority.register_shared_owner(slot_id,child.ready['identity'])
        authority.enqueue(slot_id,nonce,job_id)
        ticket=scheduler.enqueue(child.ready['identity'],job_id,nonce=nonce)
        manager=self.slots.Manager.__new__(self.slots.Manager)
        manager.db=self.db;manager.authority=authority;manager.lock=authority.lock
        manager.active={slot_id:object()}
        manager.write_job({'version':1,'job_id':job_id,'slot_id':slot_id,'state':'queued',
                           'client_key':'owner','principal_id':self.owner_id,'nonce':nonce,'cancel_requested':False,'gpu_generation':1})
        written=[];actual_write=manager.write_job
        def observed_write(record):
            written.append(record['state']);actual_write(record)
        withdraw_removed=threading.Event();grant_entered=threading.Event()
        return_cancel=threading.Event();run_grant=threading.Event()
        cancel_results=[];grant_results=[];thread_errors=[]
        original_withdraw=authority.withdraw;original_grant=authority.grant
        def withdraw_then_pause(*args):
            self.assertFalse(manager.lock._is_owned())
            result=original_withdraw(*args)
            self.assertEqual(scheduler.status(ticket)['state'],'cancelled')
            self.assertEqual(authority.queue,[])
            withdraw_removed.set()
            if not return_cancel.wait(5):raise AssertionError('cancel continuation not released')
            return result
        def grant_after_generation_write(*args):
            self.assertFalse(manager.lock._is_owned())
            self.assertEqual(manager.read_job(job_id)['gpu_generation'],3)
            grant_entered.set()
            if not run_grant.wait(5):raise AssertionError('grant continuation not released')
            return original_grant(*args)
        def call(action,payload,output):
            try:output.append(manager.shared_job_control(slot_id,action,payload))
            except Exception as exc:thread_errors.append((action,type(exc).__name__,str(exc)))
        slot_jobs=types.ModuleType(package_name+'.slot_jobs')
        slot_jobs.TERMINAL={'completed','failed','cancelled','crashed'}
        slot_render=types.ModuleType(package_name+'.slot_render')
        def unexpected_render(*args):self.fail('cancelled job reached GPU function')
        slot_render.render_batch=unexpected_render
        child_directory=self.root/'cancel-race-child';child_directory.mkdir()
        self.slots.CHILD={'directory':str(child_directory)}
        source=ast.parse((_ROOT/'slot_jobs.py').read_text())
        tick=next(n for n in source.body if isinstance(n,ast.FunctionDef) and n.name=='tick')
        worker={'__package__':package_name,'LOCK':threading.RLock(),'ACTIVE':None,
                'PENDING':{'job_id':job_id,'nonce':nonce,'spec':{}},'Path':Path,'TERMINAL':slot_jobs.TERMINAL,
                '_request_control':lambda action,payload:manager.shared_job_control(slot_id,action,payload)}
        exec(compile(ast.Module(body=[tick],type_ignores=[]),'actual_cancel_worker_tick','exec'),worker)
        with patch.dict(__import__('sys').modules,{slot_jobs.__name__:slot_jobs,slot_render.__name__:slot_render}), \
             patch.object(package,'slot_jobs',slot_jobs,create=True),patch.object(package,'slot_render',slot_render,create=True), \
             patch.object(self.slots.gpu_config,'require',return_value=None),patch.object(self.slots.gpu_config,'refresh_prior',return_value=None), \
             patch.object(manager,'write_job',side_effect=observed_write),patch.object(scheduler,'activate',wraps=scheduler.activate) as activate, \
             patch.object(authority,'withdraw',side_effect=withdraw_then_pause),patch.object(authority,'grant',side_effect=grant_after_generation_write):
            cancelling=threading.Thread(target=call,args=('job_cancel',{'job_id':job_id,'client_key':'owner','principal_id':self.owner_id},cancel_results))
            granting=threading.Thread(target=call,args=('job_grant',{'job_id':job_id,'nonce':nonce},grant_results))
            cancelling.start()
            try:
                self.assertTrue(withdraw_removed.wait(5))
                granting.start();self.assertTrue(grant_entered.wait(5))
                return_cancel.set();cancelling.join(timeout=5)
                self.assertFalse(cancelling.is_alive())
                # Immediate cancelling is legitimate: gen2 cancellation reply lost its CAS to gen3.
                self.assertEqual(cancel_results[0]['job']['state'],'cancelling')
                run_grant.set();granting.join(timeout=5)
                self.assertFalse(granting.is_alive())
                self.assertEqual(thread_errors,[])
                self.assertEqual(len(grant_results),1)
                self.assertEqual(grant_results[0]['job']['state'],'cancelled')
                self.assertFalse(grant_results[0]['granted'])
                self.assertIsNone(grant_results[0].get('execution'))
            finally:
                return_cancel.set();run_grant.set();cancelling.join(timeout=5)
                if granting.ident is not None:granting.join(timeout=5)
            # The very same pending worker must survive polling a durable cancelled ticket.
            # Stop interleaving hooks: only the actual production grant/control/tick remain.
        with patch.dict(__import__('sys').modules,{slot_jobs.__name__:slot_jobs,slot_render.__name__:slot_render}), \
             patch.object(package,'slot_jobs',slot_jobs,create=True),patch.object(package,'slot_render',slot_render,create=True), \
             patch.object(self.slots.gpu_config,'require',return_value=None),patch.object(self.slots.gpu_config,'refresh_prior',return_value=None), \
             patch.object(manager,'write_job',side_effect=observed_write),patch.object(scheduler,'activate',wraps=scheduler.activate) as poll_activate:
            poll_errors=[]
            try:worker['tick']()
            except Exception as exc:poll_errors.append((type(exc).__name__,str(exc)))
            self.assertEqual(poll_errors,[],f'worker poll lost liveness; concurrent grant outcomes: {thread_errors}')
            self.assertEqual(manager.read_job(job_id)['state'],'cancelled')
            self.assertIsNone(worker['PENDING']);self.assertIsNone(worker['ACTIVE'])
            self.assertNotIn('running',written)
            self.assertEqual(scheduler.status(ticket)['state'],'cancelled')
            activate.assert_not_called();poll_activate.assert_not_called()

    def test_missing_family_ticket_requires_exact_terminal_receipt_without_enqueue(self):
        import importlib
        from test_shared_gpu_process import Owned
        scheduler=importlib.import_module(self.slots.__package__+'.gpu_scheduler').Scheduler(self.root/'receipt-gpu')
        child=Owned(scheduler.root,'receipt-family',self.root/'receipt-owner')
        self.addCleanup(child.close)
        authority=self.slots.heavy_admission.Authority.local()
        authority.capabilities['slot']='private'
        authority.configure_shared(scheduler,child.ready['identity'])
        authority.register_shared_owner('slot',child.ready['identity'])
        nonce='e'*32
        ticket=scheduler.enqueue(child.ready['identity'],'job',nonce=nonce)
        exact={k:v for k,v in ticket.items() if k!='capability'}
        with patch.object(self.slots.gpu_config,'require',return_value=None), \
             patch.object(self.slots.gpu_config,'refresh_prior',return_value=None), \
             patch.object(scheduler,'enqueue',side_effect=AssertionError('reconciliation must not enqueue')), \
             patch.object(scheduler,'activate',side_effect=AssertionError('reconciliation must not activate')):
            for state in ('queued','offered','running','cancel_requested'):
                if state=='offered':scheduler.offer(ticket)
                if state=='running':
                    # Enter only via the saved original method; the recovery path cannot enter.
                    type(scheduler).activate(scheduler,ticket)
                elif state=='cancel_requested':scheduler.cancel(ticket)
                self.assertEqual(scheduler.status(ticket)['state'],state)
                with self.assertRaisesRegex(ValueError,'GPU_TICKET_UNKNOWN'):authority.grant('slot',nonce,'job')
            scheduler.finish(ticket)
            def readonly_status(identity):
                self.assertFalse(authority.lock._is_owned())
                return type(scheduler).status_identity(scheduler,identity)
            with patch.object(scheduler,'_write',side_effect=AssertionError('receipt query must not write')), \
                 patch.object(scheduler,'status_identity',side_effect=readonly_status):
                for _ in range(2):
                    self.assertEqual(authority.grant('slot',nonce,'job'),{'granted':False,'execution':None,'terminal':'finished'})
            for field,value in (('task_id','wrong-job'),('family_epoch','wrong-family'),('worker_epoch','wrong-worker'),
                                ('scheduler_epoch','f'*32),('reservation_nonce','a'*32)):
                with self.subTest(field=field),self.assertRaises(ValueError):
                    scheduler.status_identity({**exact,field:value})
            with self.assertRaisesRegex(ValueError,'GPU_CAPABILITY_INVALID'):
                scheduler.status({**ticket,'capability':'forged'})
            with self.assertRaisesRegex(ValueError,'GPU_TICKET_UNKNOWN'):authority.grant('slot',nonce,'wrong-job')
            with self.assertRaisesRegex(ValueError,'GPU_TICKET_UNKNOWN'):authority.grant('slot','a'*32,'job')
        self.assertEqual(authority.queue,[]);self.assertIsNone(authority.lease)

    def test_readonly_identity_honors_terminal_archive_before_ledger_commit(self):
        import importlib
        from test_shared_gpu_process import Owned
        module=importlib.import_module(self.slots.__package__+'.gpu_scheduler')
        scheduler=module.Scheduler(self.root/'archive-first-gpu')
        child=Owned(scheduler.root,'archive-first-family',self.root/'archive-first-owner')
        self.addCleanup(child.close)
        for terminal in ('cancelled','finished'):
            with self.subTest(terminal=terminal):
                ticket=scheduler.enqueue(child.ready['identity'],terminal,nonce=('a' if terminal=='cancelled' else 'b')*32)
                if terminal=='finished':scheduler.offer(ticket);scheduler.activate(ticket)
                before=(scheduler.root/'ledger.json').read_bytes()
                atomic=module.atomic
                def lost_archive_response(path,value):
                    atomic(path,value)
                    if Path(path).parent.name=='archive':raise TimeoutError('lost after archive commit, before ledger commit')
                with patch.object(module,'atomic',side_effect=lost_archive_response):
                    with self.assertRaisesRegex(TimeoutError,'before ledger commit'):
                        (scheduler.cancel if terminal=='cancelled' else scheduler.finish)(ticket)
                self.assertEqual((scheduler.root/'ledger.json').read_bytes(),before)
                exact={k:v for k,v in ticket.items() if k!='capability'}
                with patch.object(scheduler,'_write',side_effect=AssertionError('read-only lookup wrote ledger')):
                    self.assertEqual(scheduler.status_identity(exact),{'state':terminal})
                self.assertEqual((scheduler.root/'ledger.json').read_bytes(),before)

    def test_true_unknown_worker_poll_propagates_without_render(self):
        source=ast.parse((_ROOT/'slot_jobs.py').read_text())
        tick=next(n for n in source.body if isinstance(n,ast.FunctionDef) and n.name=='tick')
        failure=self.slots.heavy_admission.Refusal('GPU_TICKET_UNKNOWN')
        from s3_test_support import WRAPPING_AUTHORITY
        namespace={'authority_guard':WRAPPING_AUTHORITY,'__package__':self.slots.__package__,'LOCK':threading.RLock(),'ACTIVE':None,
                   'PENDING':{'job_id':'unknown','nonce':'a'*32,'spec':{}},'Path':Path,
                   '_request_control':lambda *args:(_ for _ in ()).throw(failure)}
        exec(compile(ast.Module(body=[tick],type_ignores=[]),'actual_unknown_tick','exec'),namespace)
        package=__import__('sys').modules[self.slots.__package__]
        module=types.ModuleType(self.slots.__package__+'.slot_render')
        module.render_batch=lambda *args:self.fail('unknown ticket reached render')
        with patch.dict(__import__('sys').modules,{module.__name__:module}),patch.object(package,'slot_render',module,create=True):
            with self.assertRaisesRegex(ValueError,'GPU_TICKET_UNKNOWN'):namespace['tick']()
        self.assertIsNone(namespace['ACTIVE'])
        self.assertEqual(namespace['PENDING']['job_id'],'unknown')

    def test_batch_restoration_and_direct_finish_precede_parent_result_http(self):
        # Execute actual tick with a trusted owner double recording the contract
        # boundary. Scheduler/real-process tests separately exercise its real run.
        events=[]
        class Owner:
            def run(self,ticket,function):
                events.append('activate')
                try:return function()
                finally:events.append('direct_finish')
        def batch(*args):
            events.append('GPU_function')
            try:raise RuntimeError('parent progress callback lost')
            finally:events.append('restoration')
        config=self.slots.gpu_config
        module=types.ModuleType(self.slots.__package__+'.slot_render');module.render_batch=batch
        package=__import__('sys').modules[self.slots.__package__]
        def control(action,payload):
            if action=='job_grant':return {'granted':True,'job':{'state':'running'},'execution':{'private':'cap'}}
            events.append('parent_result_http');raise ConnectionError('parent died')
        source=ast.parse((_ROOT/'slot_jobs.py').read_text())
        tick=next(n for n in source.body if isinstance(n,ast.FunctionDef) and n.name=='tick')
        from s3_test_support import WRAPPING_AUTHORITY
        namespace={'authority_guard':WRAPPING_AUTHORITY,'__package__':self.slots.__package__,'LOCK':threading.RLock(),
                   'PENDING':{'job_id':'test','nonce':'n','spec':{}},'ACTIVE':None,
                   '_request_control':control,'Path':Path,'TERMINAL':{'completed','failed','cancelled','crashed'}}
        self.slots.CHILD={'directory':str(self.root)}
        with patch.dict(__import__('sys').modules,{module.__name__:module}),patch.object(package,'slot_render',module,create=True),patch.object(config,'require',return_value={'owner':Owner()}):
            exec(compile(ast.Module(body=[tick],type_ignores=[]),'actual_tick','exec'),namespace)
            with self.assertRaises(ConnectionError):namespace['tick']()
        self.assertEqual(events[:5],['activate','GPU_function','restoration','direct_finish','parent_result_http'])
        self.assertIsNone(namespace['ACTIVE'])


if __name__=='__main__':unittest.main()
