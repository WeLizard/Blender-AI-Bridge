"""Actual registry/HTTP/pump lease guards with CPU-only Blender doubles."""
import ast
from contextlib import nullcontext
import importlib
import json
from pathlib import Path
import sys
import threading
import time
import types
import unittest
from test_s3_authority import PrivateHTTP,ROOT

_setup=PrivateHTTP.setUp
del PrivateHTTP

class Dispatch(unittest.TestCase):
    setUpHTTP=_setup
    def setUp(self):
        self.setUpHTTP()
        package=sys.modules['s3_http_bridge'];self.package=package
        self.leases=importlib.import_module(package.__name__+'.write_leases')
        self.revisions=importlib.import_module(package.__name__+'.revision_context')
        self.guard=importlib.import_module(package.__name__+'.authority_guard')
        self.leases.MANAGER=self.leases.LeaseManager(self.auth.AUTHORITY.validate)
        self.scene=types.SimpleNamespace(session_uid=42,value='start')
        self.revisions.TRACKER=self.revisions.RevisionTracker(self.auth.AUTHORITY.host_epoch,lambda:[self.scene],lambda scene:scene.value)
        sys.modules['bpy'].context=types.SimpleNamespace(scene=self.scene,view_layer=types.SimpleNamespace(update=lambda:None))
        self.effects=[]
        def effect(**arguments):self.effects.append(arguments);self.scene.value='own';return {'ok':True}
        source=ast.parse((ROOT/'tools/__init__.py').read_text())
        nodes=[n for n in source.body if isinstance(n,ast.FunctionDef) and n.name in {'call_tool','_text'}]
        contract=types.SimpleNamespace(_error=lambda code,*args:{'isError':True,'code':code})
        self.namespace={'authority_guard':self.guard,'TOOLS':{name:{'fn':effect,'inputSchema':{}} for name in ('scene_overview','execute_bpy_script','capture_views','create_scene')},
            'nullcontext':nullcontext,'contract_extra':types.SimpleNamespace(_preflight_capture_views=lambda **k:None),
            'render':types.SimpleNamespace(_preflight_render_viewport=lambda **k:None,_preflight_render_scene_image=lambda **k:None),
            'contract':contract,'CONTRACT_TOOLS':set(),'schema':types.SimpleNamespace(validate=lambda *a:[]),
            'slots':types.SimpleNamespace(initialize=lambda:None,admission=lambda *a:nullcontext()),
            'ToolError':type('ToolError',(Exception,),{}),'time':time,'json':json,'traceback':__import__('traceback'),
            '_log_operation':lambda *a:None}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'actual_s3_registry','exec'),self.namespace)
        registry=self.server.registry;registry.call_tool=self.namespace['call_tool'];registry._text=self.namespace['_text']
        registry.__path__=[str(ROOT/'tools')]
    def close(self):
        self.http.shutdown();self.http.server_close();self.thread.join(3);self.assertFalse(self.thread.is_alive())
    def principal(self,role):
        return self.auth.AUTHORITY.authenticate(self.auth.AUTHORITY.grant(role)['credential'])
    def call(self,principal,name,arguments=None,context=None):
        with self.auth.scope(principal),self.leases.scope(context):return self.namespace['call_tool'](name,arguments or {})
    def test_actual_registry_denies_missing_lease_and_opaque_roles_before_effects(self):
        for role in ('reader','writer'):
            result=self.call(self.principal(role),'execute_bpy_script',{'read_only':True})
            self.assertEqual(result['code'],'ROLE_FORBIDDEN')
        self.assertEqual(self.call(self.principal('admin'),'execute_bpy_script',{})['code'],'LEASE_REQUIRED')
        self.assertTrue(self.call(self.principal('admin'),'unknown_alias')['isError'])
        self.assertEqual(self.effects,[])
        self.assertFalse(self.call(self.principal('reader'),'scene_overview')['isError'])
    def test_read_only_script_needs_no_lease_and_ignores_a_dead_one(self):
        admin=self.principal('admin')
        self.assertFalse(self.call(admin,'execute_bpy_script',{'read_only':True})['isError'])
        target=self.revisions.observe()
        self.leases.MANAGER.acquire(admin,target,target['revision'],60,'reader-nonce')
        context=self.leases.MANAGER.private_delivery(admin,'reader-nonce')
        self.leases.MANAGER.release(admin,context)
        # A released/expired lease context must not fail an inspection.
        self.assertFalse(self.call(admin,'execute_bpy_script',{'read_only':True},context)['isError'])
        self.assertEqual(len(self.effects),2)
    def test_actual_main_guard_advances_own_baseline_and_rejects_manual_change(self):
        principal=self.principal('admin');target=self.revisions.observe()
        self.leases.MANAGER.acquire(principal,target,target['revision'],60,'nonce')
        context=self.leases.MANAGER.private_delivery(principal,'nonce')
        self.assertFalse(self.call(principal,'execute_bpy_script',{},context)['isError'])
        renewed=self.leases.MANAGER.private_after_write(principal,context)
        self.assertNotEqual(context['expected_revision'],renewed['expected_revision'])
        self.scene.value='manual';self.revisions.notify()
        self.assertEqual(self.call(principal,'create_scene',{},renewed)['code'],'STALE_OBSERVATION')
        self.assertEqual(len(self.effects),1)
    def test_postflush_failure_always_leaves_own_scope_and_drains(self):
        from unittest.mock import patch
        principal=self.principal('admin');target=self.revisions.observe()
        self.leases.MANAGER.acquire(principal,target,target['revision'],60,'nonce');context=self.leases.MANAGER.private_delivery(principal,'nonce')
        count=[0]
        def update():
            count[0]+=1
            if count[0]>1:raise RuntimeError('postflush failed')
        with patch.object(sys.modules['bpy'].context.view_layer,'update',side_effect=update):
            self.call(principal,'create_scene',{},context)
        self.assertEqual(self.revisions.TRACKER._own,0)
        self.assertEqual(self.leases.MANAGER.status()['state'],'free')

    def test_deferred_and_fastpath_unknown_are_denied_before_scheduling(self):
        principal=self.principal('admin')
        with self.auth.scope(principal),self.leases.scope({}):
            for name in ('open_recent_project','restore_checkpoint','unknown_alias'):
                with self.assertRaises(ValueError):self.server._dispatch({'id':1,'method':'tools/call','params':{'name':name,'arguments':{}}})
        self.assertEqual(self.server.execution.pending_count(),0)
    def test_running_http_renew_release_and_expiry_drain_until_actual_main_finally(self):
        import http.client
        issued=self.auth.AUTHORITY.grant('writer');principal=self.auth.AUTHORITY.authenticate(issued['credential'])
        now=[10.];self.leases.MANAGER.clock=lambda:now[0]
        target=self.revisions.observe();self.leases.MANAGER.acquire(principal,target,target['revision'],5,'long')
        context=self.leases.MANAGER.private_delivery(principal,'long')
        entered=threading.Event();release=threading.Event();outcomes=[];errors=[]
        def block(**arguments):
            entered.set()
            if not release.wait(5):raise AssertionError('main fixture continuation missing')
            return {'ok':True}
        self.namespace['TOOLS']['create_scene']['fn']=block
        def caller():
            try:
                with self.auth.scope(principal):outcomes.append(self.server._dispatch({'id':'long','method':'tools/call','params':{
                    'name':'create_scene','arguments':{},'_meta':{self.leases.META_KEY:context}}}))
            except BaseException as exc:errors.append(exc)
        request=threading.Thread(target=caller);pump=threading.Thread(target=self.server.execution.pump_once)
        request.start()
        try:
            deadline=time.monotonic()+2
            while not self.server.execution.pending_count() and time.monotonic()<deadline:time.sleep(.001)
            pump.start();self.assertTrue(entered.wait(2))
            connection=http.client.HTTPConnection('127.0.0.1',self.http.server_port,timeout=2)
            try:
                body={'id':'renew','method':'tools/call','params':{'name':'write_lease_renew','arguments':{'ttl_seconds':10},'_meta':{self.leases.META_KEY:context}}}
                connection.request('POST','/rpc',body=json.dumps(body),headers={'Authorization':'Bearer '+issued['credential'],'X-Blender-AI-Host-Epoch':self.auth.AUTHORITY.host_epoch,'Content-Type':'application/json'})
                response=connection.getresponse();value=json.loads(response.read())
                self.assertEqual(response.status,200);self.assertFalse(value['result']['isError'])
            finally:connection.close()
            now[0]=30.
            self.assertEqual(self.leases.MANAGER.status()['state'],'draining')
            competitor=self.principal('writer')
            with self.assertRaisesRegex(ValueError,'LEASE_HELD'):
                self.leases.MANAGER.acquire(competitor,target,target['revision'],60,'competitor')
        finally:
            release.set();request.join(3)
            if pump.ident is not None:pump.join(3)
        self.assertFalse(request.is_alive());self.assertFalse(pump.is_alive());self.assertEqual(errors,[])
        self.assertEqual(self.leases.MANAGER.status()['state'],'free')
        self.assertNotIn(context['lease_token'],json.dumps(outcomes)+json.dumps(self.server.STATE['calls']))

    def test_actual_http_acquire_secret_is_absent_generic_call_status_and_audit(self):
        import http.client
        lease_tools=importlib.import_module(self.package.__name__+'.tools.lease_tools')
        self.namespace['TOOLS'].update(lease_tools.TOOLS)
        issued=self.auth.AUTHORITY.grant('writer');target=self.revisions.observe();responses=[];errors=[]
        def request():
            connection=http.client.HTTPConnection('127.0.0.1',self.http.server_port,timeout=3)
            try:
                body={'id':'acquire','method':'tools/call','params':{'name':'write_lease_acquire','arguments':{'scene_id':target['scene_id'],'expected_revision':target['revision']},
                        '_meta':{'blender_ai_bridge/acquire_nonce':'http-nonce'}}}
                connection.request('POST','/rpc',body=json.dumps(body),headers={'Authorization':'Bearer '+issued['credential'],'X-Blender-AI-Host-Epoch':self.auth.AUTHORITY.host_epoch,'Content-Type':'application/json'})
                response=connection.getresponse();responses.append(json.loads(response.read()))
            except BaseException as exc:errors.append(exc)
            finally:connection.close()
        thread=threading.Thread(target=request);thread.start()
        try:
            deadline=time.monotonic()+2
            while not self.server.execution.pending_count() and time.monotonic()<deadline:time.sleep(.001)
            self.server.execution.pump_once()
        finally:thread.join(4)
        self.assertFalse(thread.is_alive());self.assertEqual(errors,[])
        secret=responses[0]['_bridge_private']['write_context']['lease_token']
        self.assertNotIn(secret,json.dumps(responses[0]['result'])+json.dumps(self.server.STATE['calls']))
        for call in self.server.execution._CALLS.values():
            self.assertNotIn(secret,json.dumps(self.server.execution.status(call.id)))

    def test_queued_write_checks_lease_again_at_actual_start(self):
        principal=self.principal('writer');now=[10.];self.leases.MANAGER.clock=lambda:now[0]
        target=self.revisions.observe();self.leases.MANAGER.acquire(principal,target,target['revision'],5,'queued')
        context=self.leases.MANAGER.private_delivery(principal,'queued');results=[]
        def request():
            with self.auth.scope(principal):results.append(self.server._dispatch({'id':'queued','method':'tools/call','params':{
                'name':'create_scene','arguments':{},'_meta':{self.leases.META_KEY:context}}}))
        thread=threading.Thread(target=request);thread.start()
        try:
            deadline=time.monotonic()+2
            while not self.server.execution.pending_count() and time.monotonic()<deadline:time.sleep(.001)
            now[0]=20.;self.server.execution.pump_once()
        finally:thread.join(3)
        self.assertFalse(thread.is_alive());self.assertTrue(results[0]['result']['isError']);self.assertEqual(self.effects,[])

    def test_authorized_contract_tools_keep_exact_schema_invalid_input_violations(self):
        schemas=importlib.import_module(self.package.__name__+'.tools.contract_schemas').SCHEMAS
        validator=importlib.import_module(self.package.__name__+'.tools.schema')
        self.namespace['schema']=validator;self.namespace['CONTRACT_TOOLS']=set(schemas)
        self.namespace['contract']=types.SimpleNamespace(_error=lambda code,message,details=None:{'isError':True,'code':code,'violations':(details or {}).get('violations')})
        principal=self.principal('admin');target=self.revisions.observe()
        self.leases.MANAGER.acquire(principal,target,target['revision'],60,'schema');context=self.leases.MANAGER.private_delivery(principal,'schema')
        for name,schema in schemas.items():
            self.namespace['TOOLS'][name]={'fn':lambda **kwargs:self.fail('invalid arguments reached handler'),'inputSchema':schema}
            with self.subTest(name=name):
                result=self.call(principal,name,{'caller_forged_lease_context':{}},context)
                self.assertEqual(result['code'],'INVALID_INPUT');self.assertTrue(result['violations'])
        self.assertEqual(self.effects,[])

    def test_renew_fastpath_does_not_queue_or_touch_revision_provider(self):
        from unittest.mock import patch
        principal=self.principal('writer');target=self.revisions.observe()
        self.leases.MANAGER.acquire(principal,target,target['revision'],60,'nonce');context=self.leases.MANAGER.private_delivery(principal,'nonce')
        with self.auth.scope(principal),patch.object(self.server.execution,'submit',side_effect=AssertionError('fast renew queued')), \
             patch.object(self.revisions,'observe',side_effect=AssertionError('HTTP renew touched bpy revision')):
            result=self.server._dispatch({'id':1,'method':'tools/call','params':{'name':'write_lease_renew','arguments':{'ttl_seconds':120},'_meta':{self.leases.META_KEY:context}}})
        self.assertFalse(result['result']['isError'])

if __name__=='__main__':unittest.main()
