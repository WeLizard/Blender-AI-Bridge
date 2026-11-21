"""Real dispatch/lease behavior for scene-no-effect capability preflights."""
import ast
from contextlib import nullcontext, contextmanager
import types
import unittest
import test_s3_dispatch as dispatch
from test_s3_authority import ROOT

class Preflight(unittest.TestCase):
    setUpHTTP=dispatch.Dispatch.setUpHTTP
    close=dispatch.Dispatch.close
    principal=dispatch.Dispatch.principal
    call=dispatch.Dispatch.call
    def setUp(self):
        dispatch.Dispatch.setUp(self)
        self.namespace['nullcontext']=nullcontext
        self.namespace['_log_operation']=lambda *a,**k:None
        self.namespace['contract_extra']=types.SimpleNamespace(_preflight_capture_views=lambda **k:None)
        self.namespace['render']=types.SimpleNamespace(_preflight_render_viewport=lambda **k:None,_preflight_render_scene_image=lambda **k:None)
        source=ast.parse((ROOT/'tools/contract.py').read_text())
        names={'observe_scene','_prepare_observe_scene','_preflight_observe_scene'}
        nodes=[n for n in source.body if isinstance(n,ast.FunctionDef) and n.name in names]
        def require_session(session):
            if session=='missing':raise ValueError('missing fixture session')
        ns={'_request':lambda:'request','_error':lambda code,*a:{'content':[],'isError':True,'code':code},
            'SESSION_DEFAULT':'blender','IMAGE_DELIVERY':{'image_delivery':'inline_image'},
            'vision':types.SimpleNamespace(require_session=require_session),
            'bpy':types.SimpleNamespace(context=types.SimpleNamespace(scene=types.SimpleNamespace(objects={})))}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'actual_observe_prefix','exec'),ns)
        self.namespace['contract']=types.SimpleNamespace(_error=ns['_error'],
            _preflight_observe_scene=ns.get('_preflight_observe_scene',lambda **k:None))
        self.namespace['TOOLS']['observe_scene']={'fn':ns['observe_scene'],'inputSchema':{}}
        self.actor=self.principal('admin');target=self.revisions.observe()
        self.leases.MANAGER.acquire(self.actor,target,target['revision'],60,'preflight')
        self.context=self.leases.MANAGER.private_delivery(self.actor,'preflight')
        self.before=self.leases.MANAGER.status()
    def test_direction_refusal_preserves_lease_identity_deadline_revision_and_next_write(self):
        result=self.call(self.actor,'observe_scene',{'session_id':'valid','view':{'kind':'diagnostic','direction_world':[0,0,1]}},self.context)
        self.assertEqual(result['code'],'CAPABILITY_UNAVAILABLE')
        self.assertEqual(self.leases.MANAGER.status(),self.before)
        self.assertFalse(self.call(self.actor,'create_scene',{},self.context)['isError'])
    def test_session_error_precedes_direction_and_keeps_lease(self):
        result=self.call(self.actor,'observe_scene',{'session_id':'missing','view':{'kind':'diagnostic','direction_world':[0,0,1]}},self.context)
        self.assertEqual(result['code'],'SESSION_NOT_FOUND')
        self.assertEqual(self.leases.MANAGER.status(),self.before)
    def test_same_capability_code_after_mutation_keeps_lease_at_observed_not_forged_revision(self):
        def changed(**kwargs):
            self.scene.value='partial'
            return {'content':[],'isError':True,'code':'CAPABILITY_UNAVAILABLE','_preflight':True,'_standard_revision':'forged'}
        self.namespace['TOOLS']['create_scene']['fn']=changed
        result=self.call(self.actor,'create_scene',{},self.context)
        self.assertTrue(result['isError'])
        status=self.leases.MANAGER.status()
        self.assertEqual(status['state'],'active');self.assertEqual(status['lease_id'],self.before['lease_id'])
        self.assertNotEqual(status['revision'],self.before['revision'])
        self.assertNotIn('forged',status['revision'])
        renewed=self.leases.MANAGER.private_after_write(self.actor,self.context)
        self.assertEqual(renewed['expected_revision'],status['revision'])
        self.namespace['TOOLS']['create_scene']['fn']=lambda **kwargs:{'ok':True}
        self.assertFalse(self.call(self.actor,'create_scene',{},renewed)['isError'])
    def test_managed_gate_precedes_preflight_and_keeps_lease(self):
        @contextmanager
        def deny(name):raise ValueError('MANAGED_TOOL_FORBIDDEN');yield
        self.namespace['slots'].admission=deny
        result=self.call(self.actor,'observe_scene',{'session_id':'valid','view':{'kind':'diagnostic','direction_world':[0,0,1]}},self.context)
        self.assertEqual(result['code'],'MANAGED_TOOL_FORBIDDEN')
        self.assertEqual(self.leases.MANAGER.status(),self.before)

    def test_expiry_during_validation_is_checked_again_without_renewing(self):
        now=[0.]
        self.leases.MANAGER.clock=lambda:now[0]
        self.leases.MANAGER._lease['deadline']=1.
        original=self.namespace['contract']._preflight_observe_scene
        def elapsed(**arguments):
            result=original(**arguments);now[0]=2.;return result
        self.namespace['contract']._preflight_observe_scene=elapsed
        result=self.call(self.actor,'observe_scene',{'session_id':'valid','view':{'kind':'diagnostic','direction_world':[0,0,1]}},self.context)
        self.assertEqual(result['code'],'LEASE_EXPIRED')
        self.assertEqual(self.effects,[])
    def test_capture_stale_precedes_capability_and_fallback_false_retains_lease(self):
        tree=ast.parse((ROOT/'tools/contract_extra.py').read_text())
        names={'_record','_stale','_prepare_capture_views','_preflight_capture_views','capture_views','SnapshotUnavailable'}
        nodes=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.ClassDef)) and n.name in names]
        revision=['matching']
        ns={'_request':lambda:'request','_error':self.namespace['contract']._error,
            '_observation_id':lambda o:o['observation_id'],
            'vision':types.SimpleNamespace(_load=lambda identifier:{'scene_revision':'matching'},_scene_revision=lambda:revision[0])}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'actual_capture_prefix','exec'),ns)
        self.namespace['contract_extra']=types.SimpleNamespace(_preflight_capture_views=ns['_preflight_capture_views'])
        self.namespace['TOOLS']['capture_views']['fn']=ns['capture_views']
        args={'observation':{'observation_id':'base'},'views':[],'allow_render_fallback':False}
        result=self.call(self.actor,'capture_views',args,self.context)
        self.assertEqual(result['code'],'CAPABILITY_UNAVAILABLE')
        self.assertEqual(self.leases.MANAGER.status(),self.before)
        revision[0]='stale'
        result=self.call(self.actor,'capture_views',args,self.context)
        self.assertEqual(result['code'],'STALE_OBSERVATION')
        self.assertEqual(self.leases.MANAGER.status(),self.before)
        # Real handler validates the stale observation before any capture effect.
        self.assertEqual(ns['capture_views'](observation={'observation_id':'base'},views=[],allow_render_fallback=True)['code'],'STALE_OBSERVATION')
        self.assertIsNone(ns['_preflight_capture_views'](observation={'observation_id':'base'},allow_render_fallback=True))
        self.assertFalse(self.call(self.actor,'create_scene',{},self.context)['isError'])
    def test_gpu_denial_precedes_capability_even_with_stale_scene(self):
        @contextmanager
        def deny(name):raise ValueError('GPU_BUSY');yield
        self.scene.value='manual-change';self.revisions.notify()
        self.namespace['slots'].admission=deny
        result=self.call(self.actor,'observe_scene',{'session_id':'valid','view':{'kind':'diagnostic','direction_world':[0,0,1]}},self.context)
        self.assertEqual(result['code'],'GPU_BUSY')
        self.assertEqual(self.leases.MANAGER.status(),self.before)
        self.namespace['slots'].admission=lambda *a:nullcontext()
        self.assertEqual(self.call(self.actor,'create_scene',{},self.context)['code'],'STALE_OBSERVATION')

class RenderPreflight(unittest.TestCase):
    setUpHTTP=dispatch.Dispatch.setUpHTTP
    close=dispatch.Dispatch.close
    principal=dispatch.Dispatch.principal
    call=dispatch.Dispatch.call
    def setUp(self):
        dispatch.Dispatch.setUp(self)
        self.namespace['nullcontext']=nullcontext
        self.scene.camera=object()
        self.scene.compositing_node_group=types.SimpleNamespace(nodes=[])
        self.scene.render=types.SimpleNamespace(use_compositing=True,engine='CYCLES')
        tree=ast.parse((ROOT/'tools/render.py').read_text())
        names={'_preflight_render_viewport','_preflight_render_scene_image','_preflight_empty_compositor'}
        nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
        ns={'bpy':types.SimpleNamespace(context=types.SimpleNamespace(scene=self.scene)),
            'VIEW_DIRECTIONS':{'front':(0,-1,0)},'ToolError':self.namespace['ToolError']}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'actual_render_preflight','exec'),ns)
        self.namespace['render']=types.SimpleNamespace(**{n:ns[n] for n in names if n in ns})
        self.namespace['TOOLS']['render_viewport']={'fn':lambda **k:{'ok':True},'inputSchema':{}}
        self.namespace['TOOLS']['render_scene_image']={'fn':lambda **k:{'ok':True},'inputSchema':{}}
        self.actor=self.principal('admin');target=self.revisions.observe()
        self.leases.MANAGER.acquire(self.actor,target,target['revision'],60,'render')
        self.context=self.leases.MANAGER.private_delivery(self.actor,'render');self.before=self.leases.MANAGER.status()
    def test_enabled_empty_final_refuses_before_effects_retains_lease_and_next_valid_render(self):
        before=dict(vars(self.scene.render))
        result=self.call(self.actor,'render_viewport',{'quality':'final'},self.context)
        self.assertTrue(result.get('isError',False))
        self.assertIn('compositor',str(result).lower())
        self.assertEqual(self.leases.MANAGER.status(),self.before)
        self.assertEqual(vars(self.scene.render),before)
        self.scene.render.use_compositing=False
        self.assertFalse(self.call(self.actor,'render_viewport',{'quality':'final'},self.context).get('isError',False))
    def test_none_disabled_fast_unknown_engine_are_never_rejected_as_empty(self):
        cases=[('none','final','auto'),('disabled','final','auto'),('empty','fast','auto'),('empty','final','not-an-engine')]
        for tree,quality,engine in cases:
            self.scene.compositing_node_group=None if tree=='none' else types.SimpleNamespace(nodes=[])
            self.scene.render.use_compositing=tree!='disabled'
            self.namespace['render']._preflight_render_viewport(quality=quality,engine=engine)

class PostWriteLog(unittest.TestCase):
    setUpHTTP=dispatch.Dispatch.setUpHTTP
    close=dispatch.Dispatch.close
    principal=dispatch.Dispatch.principal
    call=dispatch.Dispatch.call
    def setUp(self):
        dispatch.Dispatch.setUp(self)
        import tempfile, time, json, uuid
        from datetime import datetime, timezone
        from unittest.mock import patch
        from pathlib import Path
        self.tmp=tempfile.TemporaryDirectory(dir=r'F:\Temp');self.addCleanup(self.tmp.cleanup)
        self.hashes=[]
        def fingerprint(scene):self.hashes.append('lease');return scene.value
        def post_fingerprint(scene,receipt):
            self.hashes.append('post');receipt['scene_revision']='standard:'+scene.value
            return scene.value
        self.revisions.TRACKER.fingerprint=fingerprint
        self.revisions.TRACKER.fingerprint_with_receipt=post_fingerprint
        self.actor=self.principal('admin');target=self.revisions.observe()
        self.leases.MANAGER.acquire(self.actor,target,target['revision'],60,'log')
        self.context=self.leases.MANAGER.private_delivery(self.actor,'log');self.hashes.clear()
        def fallback():self.hashes.append('logging');return 'fallback-standard'
        path=ROOT/'tools/operations.py';tree=ast.parse(path.read_text())
        names={'record_operation','_args_summary','_safe','_objects_from_result','_now'}
        nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
        ns={'time':time,'uuid':uuid,'json':json,'datetime':datetime,'timezone':timezone,
            'client_context':types.SimpleNamespace(snapshot=lambda:{'lease_id':'','lease_label':''}),
            'MUTATING':{'create_scene'},'_REVISION_MISSING':object(),'_scene_revision':fallback,
            'LOG_PATH':Path(self.tmp.name)/'ops.jsonl','_trim':lambda:None}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'actual_operation_recorder','exec'),ns)
        self.log=ns
        self.namespace['operations']=types.SimpleNamespace(record_operation=ns['record_operation'])
        self.namespace['nullcontext']=nullcontext
        registry_tree=ast.parse((ROOT/'tools/__init__.py').read_text())
        node=next(n for n in registry_tree.body if isinstance(n,ast.FunctionDef) and n.name=='_log_operation')
        exec(compile(ast.Module(body=[node],type_ignores=[]),'actual_log_dispatch','exec'),self.namespace)
    def records(self):
        import json
        return [json.loads(line) for line in self.log['LOG_PATH'].read_text().splitlines()]
    def test_success_logs_exact_post_standard_without_third_hash_or_client_forgery(self):
        def own(**kwargs):
            self.scene.value='changed'
            return {'content':[],'isError':False,'_standard_revision':'forged','structuredContent':{'_standard_revision':'forged'}}
        self.namespace['TOOLS']['create_scene']['fn']=own
        self.assertFalse(self.call(self.actor,'create_scene',{},self.context)['isError'])
        self.assertEqual(self.hashes,['lease','post'])
        self.assertEqual(self.records()[0]['scene_revision'],'standard:changed')
        self.assertEqual(self.leases.MANAGER.status()['state'],'active')
    def test_unknown_failure_uses_legacy_fallback_and_keeps_lease(self):
        def broken(**kwargs):self.scene.value='partial';raise RuntimeError('unknown failure')
        self.namespace['TOOLS']['create_scene']['fn']=broken
        self.assertTrue(self.call(self.actor,'create_scene',{},self.context)['isError'])
        self.assertEqual(self.hashes,['lease','post','logging'])
        self.assertEqual(self.records()[0]['scene_revision'],'fallback-standard')
        self.assertEqual(self.leases.MANAGER.status()['state'],'active')
    def test_postflush_uncertainty_never_reuses_collected_standard(self):
        count=[0]
        def update():
            count[0]+=1
            if count[0]==2:raise RuntimeError('postflush failure')
        self.namespace['TOOLS']['create_scene']['fn']=lambda **k:{'ok':True}
        import sys
        sys.modules['bpy'].context.view_layer.update=update
        self.call(self.actor,'create_scene',{},self.context)
        self.assertEqual(self.hashes,['lease','post','logging'])
        self.assertEqual(self.leases.MANAGER.status()['state'],'free')
        self.assertEqual(self.records()[0]['scene_revision'],'fallback-standard')

if __name__=='__main__':unittest.main()
