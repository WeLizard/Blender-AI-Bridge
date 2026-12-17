"""Portable authority/lease security invariants, no Blender imports."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]/'addon/blender_ai_bridge'
def load(name):
    path=ROOT/(name+'.py')
    spec=importlib.util.spec_from_file_location('s3_'+name,path)
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
    return module

class Principals(unittest.TestCase):
    def setUp(self):
        self.assertTrue((ROOT/'principal_auth.py').exists(),'server-verified principals are mandatory')
        self.mod=load('principal_auth');self.auth=self.mod.Authority('admin-secret')
    def test_principal_is_not_label_and_roles_cannot_be_forged(self):
        issued=self.auth.grant('writer')
        actor=self.auth.authenticate(issued['credential'],self.auth.host_epoch)
        self.assertEqual(actor['role'],'writer');self.assertNotEqual(actor['principal_id'],'same-client-key')
        self.assertNotIn('credential',actor)
        with self.assertRaisesRegex(ValueError,'CREDENTIAL'):self.auth.authenticate('same-client-key.admin',self.auth.host_epoch)
        with self.assertRaisesRegex(ValueError,'CREDENTIAL'):self.auth.authenticate(issued['credential'],'wrong-host')
        forged={**actor,'role':'admin'}
        with self.assertRaisesRegex(ValueError,'CREDENTIAL'):self.auth.validate(forged)
    def test_revocation_invalidates_snapshots_and_child_delegation(self):
        writer=self.auth.grant('writer');principal=self.auth.authenticate(writer['credential'],self.auth.host_epoch)
        child=self.auth.delegate(principal,'slot')
        scoped=self.auth.validate({key:value for key,value in child.items() if key!='credential'})
        self.assertEqual(scoped['scope'],'slot');self.assertEqual(scoped['owner_principal_id'],principal['principal_id'])
        self.auth.revoke(principal['principal_id'])
        for snapshot in (principal,scoped):
            with self.assertRaisesRegex(ValueError,'CREDENTIAL_REVOKED'):self.auth.validate(snapshot)
    def test_factory_child_scope_revalidates_original_parent_and_unreachable_denies(self):
        writer=self.auth.grant('writer');parent=self.auth.authenticate(writer['credential'])
        issued=self.auth.delegate(parent,'slot')
        child=self.mod.Authority('child-admin',child_scope='slot')
        calls=[]
        def validate_parent():
            self.assertFalse(child.lock._is_owned())
            calls.append(True)
            self.auth.validate({k:v for k,v in issued.items() if k!='credential'})
            return True
        child.import_delegation(issued,validate_parent)
        principal=child.authenticate(issued['credential'],child.host_epoch)
        self.assertEqual(principal['owner_principal_id'],parent['principal_id'])
        self.assertEqual(principal['scope'],'slot');self.assertEqual(principal['role'],'writer')
        effects=load('effect_manifest');effects.authorize('slot_transform',principal)
        with self.assertRaises(ValueError):effects.authorize('execute_bpy_script',principal)
        self.auth.revoke(parent['principal_id'])
        with self.assertRaisesRegex(ValueError,'CREDENTIAL'):child.validate(principal)
        from unittest.mock import patch
        with patch.dict(child._validators,{principal['principal_id']:lambda:(_ for _ in ()).throw(TimeoutError())}):
            with self.assertRaisesRegex(ValueError,'CREDENTIAL_PARENT_UNREACHABLE'):child.validate(principal)
        self.assertTrue(calls)

    def test_admin_is_explicit_and_capacity_fails_closed(self):
        self.assertEqual(self.auth.authenticate('admin-secret')['role'],'admin')
        with self.assertRaisesRegex(ValueError,'ROLE_INVALID'):self.auth.grant('owner')
        self.assertNotIn('admin-secret',str(self.auth.public()))
        self.assertTrue(all('credential' not in row and 'hash' not in row for row in self.auth.public()))

class ExplicitProxy(unittest.TestCase):
    def test_configured_null_credential_file_never_falls_back_to_admin(self):
        import tempfile,json,os
        from unittest.mock import patch
        proxy=load('mcp_server')
        with tempfile.TemporaryDirectory(dir=r'F:\Temp') as directory:
            path=Path(directory)/'credential.json'
            for text in ('null','[]','7','"text"','{}','{"credential":"secret"}','{invalid'):
                path.write_text(text)
                with self.subTest(text=text),patch.dict(os.environ,{'BLENDER_AI_BRIDGE_CREDENTIAL_FILE':str(path)}), \
                     patch.object(proxy.core,'discover',side_effect=AssertionError('invalid config tried admin discovery')):
                    with self.assertRaisesRegex(ValueError,'CREDENTIAL_INVALID'):proxy.Stdio()
            with self.assertRaisesRegex(ValueError,'CREDENTIAL_INVALID'):proxy.Stdio(credential=None)

    def test_explicit_select_pin_release_propagate_auth_failure_without_committing(self):
        from unittest.mock import patch
        proxy=load('mcp_server')
        for status in (401,403):
            for tool,args in (('bridge_select_instance',{'instance_id':'instance'}),('bridge_pin_scene',{'scene_name':'New'}),('bridge_release_scene',{})):
                with self.subTest(status=status,tool=tool):
                    client=proxy.Stdio('instance',credential={'instance_id':'instance','host_epoch':'epoch','credential':'principal.secret','port':1234})
                    client.selected_instance_id=None;client.pinned_scene='Before';client.lease_context={'lease_token':'secret'}
                    with patch.object(proxy.core,'discover',side_effect=AssertionError('weak auth tried admin')), \
                         patch.object(proxy.core,'local_request',return_value=(status,b'{"error":"CREDENTIAL_REVOKED"}')):
                        with self.assertRaisesRegex(proxy.RpcError,'CREDENTIAL_REVOKED'):client._proxy_tool(tool,args)
                    self.assertEqual(client.lease_context,{})
                    self.assertEqual(client.pinned_scene,'Before')
                    self.assertIsNone(client.selected_instance_id)

    def test_stdio_lease_required_adds_only_local_guidance(self):
        import io
        import json
        from unittest.mock import patch

        proxy = load("mcp_server")
        client = proxy.Stdio(credential={
            "instance_id": "instance", "host_epoch": "epoch",
            "credential": "principal.secret", "port": 1234,
        })
        request = {
            "jsonrpc": "2.0", "id": 17, "method": "tools/call",
            "params": {"name": "viewport_frame", "arguments": {}},
        }
        for message in ("LEASE_REQUIRED", "LEASE_REQUIRED: other failure"):
            with self.subTest(message=message):
                response = {
                    "error": {"code": -32000, "message": message, "data": {"secret": "transport-secret"}},
                    "_bridge_private": {"write_context": {"lease_token": "private-secret"}},
                }
                stdout = io.StringIO()
                with patch.object(proxy.core,"local_request", return_value=(200, json.dumps(response).encode())) as send, \
                     patch.object(proxy.sys, "stdout", stdout):
                    client.handle(request)

                send.assert_called_once()
                self.assertEqual(send.call_args.args[1:3], ("POST", "/rpc"))
                self.assertEqual(json.loads(send.call_args.kwargs["body"])["params"]["name"], "viewport_frame")
                reply = json.loads(stdout.getvalue())
                self.assertEqual(reply["jsonrpc"], "2.0")
                self.assertEqual(reply["id"], 17)
                error = reply["error"]
                self.assertEqual(error["code"], -32000)
                self.assertNotIn("secret", stdout.getvalue())
                self.assertEqual(client.lease_context, {})
                if message == "LEASE_REQUIRED":
                    self.assertTrue(error["message"].startswith("LEASE_REQUIRED"))
                    self.assertLess(
                        error["message"].index("observe_write_context"),
                        error["message"].index("write_lease_acquire"),
                    )
                    self.assertEqual(set(error["data"]), {"hint"})
                    hint = error["data"]["hint"]
                    self.assertLess(hint.index("observe_write_context"), hint.index("write_lease_acquire"))
                    for text in ("scene_id", "revision", "expected_revision", "same proxy", "authorized"):
                        self.assertIn(text, hint)
                else:
                    self.assertEqual(error["message"], message)
                    self.assertEqual(set(error), {"code", "message"})

    def test_lost_acquire_response_reuses_private_nonce_across_new_rpc_id(self):
        from unittest.mock import patch
        proxy=load('mcp_server');client=proxy.Stdio();client.record={'instance_id':'instance','host_epoch':'epoch','token':'admin','port':1}
        nonces=[]
        def transport(record,request):
            nonces.append(request['params']['_meta']['blender_ai_bridge/acquire_nonce'])
            if len(nonces)==1:raise TimeoutError('lost HTTP response')
            return proxy.TransportResult({'ok':True},{'write_context':{'lease_token':'private'}})
        with patch.object(proxy.core,'forward',side_effect=transport):
            with self.assertRaises(TimeoutError):client.forward({'id':1,'method':'tools/call','params':{'name':'write_lease_acquire','arguments':{'scene_id':'scene','expected_revision':'rev'}}})
            client.forward({'id':2,'method':'tools/call','params':{'name':'write_lease_acquire','arguments':{'scene_id':'scene','expected_revision':'rev'}}})
        self.assertEqual(nonces[0],nonces[1])
    def test_credential_rpc_revocation_race_clears_private_holder_cache(self):
        from unittest.mock import patch
        proxy=load('mcp_server');client=proxy.Stdio();client.record={'instance_id':'instance','token':'admin','port':1};client.lease_context={'lease_token':'private'}
        with patch.object(proxy.core,'local_request',return_value=(200,b'{"error":{"message":"CREDENTIAL_REVOKED"}}')):
            with self.assertRaisesRegex(proxy.RpcError,'CREDENTIAL_REVOKED'):client.forward({'method':'tools/list','params':{}})
        self.assertEqual(client.lease_context,{})

    def test_explicit_credential_failure_has_no_admin_discovery_fallback(self):
        proxy=load('mcp_server')
        self.assertIn('credential',__import__('inspect').signature(proxy.Stdio).parameters,'explicit weak proxy mode is required')
        from unittest.mock import patch
        client=proxy.Stdio('instance',credential={'instance_id':'instance','host_epoch':'epoch','credential':'principal.secret','port':1234})
        with patch.object(proxy.core,'discover',side_effect=AssertionError('weak proxy tried admin discovery')), \
             patch.object(proxy.core,'local_request',return_value=(403,b'{"error":"CREDENTIAL_REVOKED"}')):
            with self.assertRaisesRegex(proxy.RpcError,'CREDENTIAL_REVOKED'):
                client.forward({'method':'tools/list','params':{}})
        self.assertEqual(client.lease_context,{})

class LeaseCore(unittest.TestCase):
    def setUp(self):
        self.assertTrue((ROOT/'write_leases.py').exists(),'mandatory host-wide leases are required')
        self.mod=load('write_leases');self.auth=load('principal_auth').Authority('admin')
        self.a=self.auth.authenticate(self.auth.grant('writer')['credential']);self.b=self.auth.authenticate(self.auth.grant('writer')['credential'])
        self.now=[10.0];self.manager=self.mod.LeaseManager(self.auth.validate,clock=lambda:self.now[0])
        self.target={'host_epoch':self.auth.host_epoch,'document_epoch':'document','scene_id':'scene','revision':'revision'}
    def acquire(self,principal=None,nonce='nonce'):
        return self.manager.acquire(principal or self.a,self.target,'revision',5,nonce)
    def context(self,principal=None,nonce='nonce'):
        return self.manager.private_delivery(principal or self.a,nonce)
    def test_missing_admin_lease_wrong_token_and_same_label_do_not_authorize(self):
        with self.assertRaisesRegex(ValueError,'LEASE_REQUIRED'):self.manager.begin(self.a,{},self.target)
        self.acquire();context=self.context()
        with self.assertRaisesRegex(ValueError,'LEASE'):self.manager.begin(self.b,context,self.target)
        with self.assertRaisesRegex(ValueError,'LEASE'):self.manager.begin(self.a,{**context,'lease_token':'forged'},self.target)
    def test_running_expiry_and_release_drain_until_trusted_finally(self):
        self.acquire();context=self.context();receipt=self.manager.begin(self.a,context,self.target)
        self.now[0]+=10
        with self.assertRaisesRegex(ValueError,'LEASE'):self.manager.renew(self.a,context,5)
        self.assertEqual(self.manager.status()['state'],'draining')
        with self.assertRaisesRegex(ValueError,'LEASE_HELD'):self.acquire(self.b,'other')
        self.manager.finish(receipt,self.target)
        self.assertEqual(self.manager.status()['state'],'free')
        self.acquire(self.b,'other')
    def test_release_during_inflight_prohibits_handoff_until_trusted_finally(self):
        self.acquire();context=self.context();receipt=self.manager.begin(self.a,context,self.target)
        self.assertEqual(self.manager.release(self.a,context)['state'],'draining')
        with self.assertRaisesRegex(ValueError,'LEASE_HELD'):self.acquire(self.b,'competitor')
        self.manager.finish(receipt,self.target)
        self.assertEqual(self.manager.status()['state'],'free')

    def test_revoke_blocks_new_write_but_running_is_not_released(self):
        self.acquire();context=self.context();receipt=self.manager.begin(self.a,context,self.target)
        self.auth.revoke(self.a['principal_id'])
        with self.assertRaisesRegex(ValueError,'CREDENTIAL'):self.manager.begin(self.a,context,self.target)
        with self.assertRaisesRegex(ValueError,'LEASE_HELD'):self.acquire(self.b,'other')
        self.manager.finish(receipt,self.target)
        self.assertEqual(self.manager.status()['state'],'free')
    def test_lost_acquire_response_is_idempotent_public_only_and_no_second_lease(self):
        public=self.acquire();private=self.context()
        self.assertEqual(public,self.acquire())
        self.assertNotIn(private['lease_token'],str(public)+str(self.manager.status()))
        with self.assertRaisesRegex(ValueError,'LEASE_HELD'):self.acquire(nonce='another')
        with self.assertRaisesRegex(ValueError,'LEASE'):self.manager.private_delivery(self.b,'nonce')
    def test_queued_expiry_and_revision_conflict_fail_before_effects(self):
        self.acquire();context=self.context()
        with self.assertRaisesRegex(ValueError,'STALE_OBSERVATION'):
            self.manager.begin(self.a,context,{**self.target,'revision':'manual'})
        self.now[0]+=10
        with self.assertRaisesRegex(ValueError,'LEASE_EXPIRED'):self.manager.begin(self.a,context,self.target)
    def test_coedit_rebases_owner_edits_but_keeps_exclusivity_and_targets(self):
        self.mod.set_coedit(True)
        try:
            public=self.manager.acquire(self.a,{**self.target,'revision':'owner-moved'},'revision',5,'nonce')
            self.assertEqual(public['coedit_rebases'],1)
            context=self.context()
            receipt=self.manager.begin(self.a,context,{**self.target,'revision':'owner-again'})
            self.manager.finish(receipt,{**self.target,'revision':'after-agent'})
            self.manager.begin(self.a,context,{**self.target,'revision':'owner-third'})
            self.assertEqual(self.manager.status()['coedit_rebases'],3)
            with self.assertRaisesRegex(ValueError,'LEASE_HELD'):self.acquire(self.b,'other')
            with self.assertRaisesRegex(ValueError,'LEASE_TARGET_CHANGED'):
                self.manager.begin(self.a,context,{**self.target,'document_epoch':'reloaded'})
            with self.assertRaisesRegex(ValueError,'LEASE'):self.manager.begin(self.b,context,self.target)
        finally:
            self.mod.set_coedit(False)
    def test_coedit_off_by_default(self):
        self.assertFalse(self.mod.COEDIT)
        with self.assertRaisesRegex(ValueError,'STALE_OBSERVATION'):
            self.manager.acquire(self.a,{**self.target,'revision':'owner-moved'},'revision',5,'nonce')
    def owner(self,keys=(),unknown=False):
        return lambda revision:(frozenset(keys),unknown)
    def test_benign_owner_activity_rebases_without_coedit(self):
        self.assertFalse(self.mod.COEDIT)
        public=self.manager.acquire(self.a,{**self.target,'revision':'selected'},'revision',5,'nonce',changes_since=self.owner())
        self.assertEqual(public['coedit_rebases'],1)
        context=self.context()
        receipt=self.manager.begin(self.a,context,{**self.target,'revision':'annotated'},changes_since=self.owner())
        self.manager.finish(receipt,{**self.target,'revision':'after-agent'})
        self.assertEqual(self.manager.status()['coedit_rebases'],2)
        self.assertEqual(self.manager.status()['state'],'active')
    def test_unknown_or_content_owner_edit_is_stale_without_coedit(self):
        self.acquire();context=self.context()
        for keys,unknown in ((('Object:Chair',),False),((),True)):
            with self.subTest(keys=keys,unknown=unknown),self.assertRaisesRegex(ValueError,'STALE_OBSERVATION'):
                self.manager.begin(self.a,context,{**self.target,'revision':'owner'},changes_since=self.owner(keys,unknown))
        with self.assertRaisesRegex(ValueError,'STALE_OBSERVATION'):
            self.manager.begin(self.a,context,{**self.target,'revision':'owner'})
    def test_owner_edit_of_written_datablock_conflicts_even_with_coedit(self):
        self.mod.set_coedit(True)
        try:
            self.acquire();context=self.context()
            receipt=self.manager.begin(self.a,context,self.target)
            self.manager.finish(receipt,{**self.target,'revision':'wrote-suit'},{'Object:Suit':'d1','Material:Carbon':'m1'})
            self.assertEqual(self.manager.status()['written_ids'],2)
            changed=self.owner(('Object:Suit',))
            # Edit Mode enter/exit tags geometry but keeps the content digest: rebase.
            receipt=self.manager.begin(self.a,context,{**self.target,'revision':'tab'},changes_since=changed,digest=lambda key:'d1')
            self.manager.finish(receipt,{**self.target,'revision':'tab'})
            for digest in (lambda key:'d2',lambda key:None):
                with self.assertRaisesRegex(ValueError,'LEASE_CONFLICT: .*Object:Suit'):
                    self.manager.begin(self.a,context,{**self.target,'revision':'moved'},changes_since=changed,digest=digest)
            with self.assertRaisesRegex(ValueError,'LEASE_CONFLICT: .*Material:Carbon'):
                self.manager.begin(self.a,context,{**self.target,'revision':'material'},changes_since=self.owner(('Material:Carbon',)))
            # An unrelated owner edit still rebases under co-editing.
            self.manager.begin(self.a,context,{**self.target,'revision':'chair'},changes_since=self.owner(('Object:Chair',)),digest=lambda key:'x')
            self.assertEqual(self.manager.status()['state'],'active')
        finally:
            self.mod.set_coedit(False)
    def test_failed_call_keeps_lease_and_cleanup_uncertainty_closes(self):
        self.acquire();context=self.context()
        receipt=self.manager.begin(self.a,context,self.target)
        self.manager.finish(receipt,{**self.target,'revision':'partial'})
        self.assertEqual(self.manager.private_after_write(self.a,context)['expected_revision'],'partial')
        receipt=self.manager.begin(self.a,context,{**self.target,'revision':'partial'})
        self.manager.finish(receipt,None)
        self.assertEqual(self.manager.status()['state'],'free')

class OwnerChangeLog(unittest.TestCase):
    def setUp(self):
        import types
        self.mod=load('revision_context')
        self.scene=types.SimpleNamespace(session_uid=7,value='start')
        self.tracker=self.mod.RevisionTracker('host',lambda:[self.scene],lambda scene:scene.value)
    def test_selection_view_annotation_are_benign_and_content_edits_are_logged(self):
        revision=self.tracker.observe()['revision']
        self.tracker.notify([('Mesh','Suit',False,False,True),('Object','Suit',False,False,True),('Scene','Scene',False,False,False),
                             ('Annotation','Annotations',True,False,False),('Screen','Layout',False,False,False)])
        self.assertEqual(self.tracker.changes_since(revision),(frozenset(),False))
        self.tracker.notify([('Object','Suit',True,True,True),('Material','Carbon',False,False,True)])
        self.assertEqual(self.tracker.changes_since(revision),(frozenset({'Object:Suit','Material:Carbon'}),False))
        later=self.tracker.observe()['revision']
        self.assertEqual(self.tracker.changes_since(later),(frozenset(),False))
    def test_agent_window_events_are_the_agents_and_unknown_scopes_are_flagged(self):
        revision=self.tracker.observe()['revision']
        self.tracker.begin_own()
        self.tracker.notify([('Object','Suit',True,False,True),('Mesh','Suit',False,False,True)])
        self.assertEqual(self.tracker.take_own_keys(),frozenset({'Object:Suit'}))
        self.tracker.finish_own(None)
        self.assertEqual(self.tracker.changes_since(revision),(frozenset(),False))
        self.tracker.notify()
        self.assertEqual(self.tracker.changes_since(revision),(frozenset(),True))
        self.assertEqual(self.tracker.changes_since('never-observed'),(frozenset(),True))
    def test_edit_mode_switch_tags_are_benign_but_edits_inside_edit_mode_are_not(self):
        edited=frozenset({'Object:Suit','Mesh:SuitMesh'})
        tags=[('Object','Suit',True,True,True),('Mesh','SuitMesh',True,True,True)]
        self.tracker.notify([],'OBJECT',frozenset())
        revision=self.tracker.observe()['revision']
        self.tracker.notify(tags,'EDIT_MESH',edited)
        self.tracker.notify([('Mesh','SuitMesh',False,False,True)],'EDIT_MESH',edited)
        self.tracker.notify(tags,'OBJECT',frozenset())
        self.assertEqual(self.tracker.changes_since(revision),(frozenset(),False))
        self.tracker.notify(tags,'EDIT_MESH',edited)
        self.tracker.notify([('Mesh','SuitMesh',True,False,False)],'EDIT_MESH',edited)
        self.assertEqual(self.tracker.changes_since(revision),(frozenset({'Mesh:SuitMesh'}),False))
    def test_bounded_log_overflow_reports_unknown(self):
        revision=self.tracker.observe()['revision']
        for index in range(self.mod.MAX_CHANGE_LOG+5):
            self.tracker.notify([('Object',f'O{index}',True,False,False)])
        self.assertTrue(self.tracker.changes_since(revision)[1])

class PrivateSecrets(unittest.TestCase):
    def test_private_adapter_never_places_secret_in_public_result_or_proxy_output(self):
        import json
        from unittest.mock import patch
        leases=load('write_leases');auth=load('principal_auth').Authority('admin')
        principal=auth.authenticate('admin');manager=leases.LeaseManager(auth.validate)
        target={'host_epoch':auth.host_epoch,'document_epoch':'doc','scene_id':'scene','revision':'revision'}
        public=manager.acquire(principal,target,'revision',60,'private-nonce')
        response=load('private_http').PrivateDelivery(manager).attach({'result':public},principal,acquire_nonce='private-nonce')
        secret=response['_bridge_private']['write_context']['lease_token']
        self.assertNotIn(secret,json.dumps(response['result'])+json.dumps(manager.status()))
        proxy=load('mcp_server');client=proxy.Stdio();client.record={'instance_id':'instance','token':'admin','port':1}
        with patch.object(proxy.core,'forward',return_value=proxy.TransportResult(public,response['_bridge_private'])):
            result=client.forward({'id':1,'method':'tools/call','params':{'name':'write_lease_acquire','arguments':{'scene_id':'scene','expected_revision':'revision'}}})
        self.assertNotIn(secret,json.dumps(result));self.assertEqual(client.lease_context['lease_token'],secret)
        with self.assertRaisesRegex(proxy.RpcError,'RESERVED_META'):
            client.forward({'method':'tools/call','params':{'_meta':{'blender_ai_bridge/write_context':{'lease_token':'spoof'}}}})

class TrustedEffects(unittest.TestCase):
    def setUp(self):
        self.assertTrue((ROOT/'effect_manifest.py').exists(),'trusted exhaustive default-deny manifest required')
        self.effects=load('effect_manifest')
    def test_unknown_and_reader_opaque_even_read_only_are_denied(self):
        for name in ('execute_bpy_script','call_addon_operator'):
            for role in ('reader','writer'):
                with self.subTest(name=name,role=role),self.assertRaisesRegex(ValueError,'ROLE_FORBIDDEN'):
                    self.effects.authorize(name,{'role':role,'scope':''})
        with self.assertRaisesRegex(ValueError,'TOOL_EFFECT_UNKNOWN'):self.effects.authorize('unknown_alias',{'role':'admin','scope':''})
    def test_all_registry_groups_are_covered_and_deferred_effects_denied(self):
        import ast
        names={'slot_set_pose','slot_set_shape_keys','slot_set_visibility','slot_measure','bridge_clients'}
        for path in (ROOT/'tools').glob('*.py'):
            for node in ast.parse(path.read_text(encoding='utf-8-sig')).body:
                if isinstance(node,ast.Assign) and isinstance(node.value,ast.Dict) and any(isinstance(t,ast.Name) and t.id=='TOOLS' for t in node.targets):
                    names.update(k.value for k in node.value.keys if isinstance(k,ast.Constant))
        self.assertFalse(names-set(self.effects.MANIFEST))
        for name in ('open_recent_project','restore_checkpoint'):
            with self.assertRaisesRegex(ValueError,'LEASE_UNSUPPORTED_DEFERRED_EFFECT'):
                self.effects.authorize(name,{'role':'admin','scope':''})
    def test_asset_inspection_is_private_producer_for_writer_not_reader_or_master_lease(self):
        with self.assertRaisesRegex(ValueError,'ROLE_FORBIDDEN'):
            self.effects.authorize('inspect_asset',{'role':'reader','scope':''})
        declaration=self.effects.authorize('inspect_asset',{'role':'writer','scope':''})
        self.assertEqual(declaration['effects'],('private_workspace_write',))
        self.assertEqual(declaration['completion_mode'],'synchronous')
        self.assertFalse(self.effects.requires_lease(declaration))

    def test_frame_pose_inspections_are_always_writer_lease_effects(self):
        for name in ('inspect_scene','inspect_deformation','compare_observations','vision_compare_observations','inspect_moodboard_image'):
            with self.subTest(tool=name):
                for arguments in ({},{'read_only':True},{'frame':None}):
                    with self.assertRaisesRegex(ValueError,'ROLE_FORBIDDEN'):
                        self.effects.authorize(name,{'role':'reader','scope':''},arguments)
                declaration=self.effects.authorize(name,{'role':'writer','scope':''},{})
                self.assertIn('transient_live_write',declaration['effects'])
                self.assertTrue(self.effects.requires_lease(declaration))
        self.effects.authorize('inspect_object',{'role':'reader','scope':''})
        self.effects.authorize('inspect_material',{'role':'reader','scope':''})

    def test_observation_render_is_transient_write_and_scoped_child_cannot_get_raw(self):
        self.assertIn('transient_live_write',self.effects.MANIFEST['capture_views']['effects'])
        for name in ('execute_bpy_script','create_scene','call_addon_operator'):
            with self.assertRaises(ValueError):self.effects.authorize(name,{'role':'writer','scope':'child'})
        self.effects.authorize('slot_transform',{'role':'writer','scope':'child'})

class RevisionEpochs(unittest.TestCase):
    def setUp(self):
        self.assertTrue((ROOT/'revision_context.py').exists(),'server-owned document/scene/revision epochs required')
        self.mod=load('revision_context')
        import types
        self.scene=types.SimpleNamespace(session_uid=1,name='Scene',value='initial')
        self.scenes=[self.scene]
        self.tracker=self.mod.RevisionTracker('host',lambda:list(self.scenes),lambda scene:scene.value)
    def test_rename_stable_manual_change_and_document_reload_invalidate(self):
        before=self.tracker.observe();self.scene.name='Renamed'
        self.assertEqual(before,self.tracker.observe(before['scene_id']))
        self.scene.value='manual';self.tracker.notify()
        changed=self.tracker.observe(before['scene_id'])
        self.assertNotEqual(before['revision'],changed['revision'])
        self.tracker.invalidate();after=self.tracker.observe()
        self.assertNotEqual(before['document_epoch'],after['document_epoch'])
        with self.assertRaisesRegex(ValueError,'SCENE_NOT_FOUND'):self.tracker.observe(before['scene_id'])
    def test_event_outside_bounded_fingerprint_still_invalidates_revision(self):
        before=self.tracker.observe();self.tracker.notify()
        self.assertNotEqual(before['revision'],self.tracker.observe(before['scene_id'])['revision'])

    def test_own_write_advances_and_late_notification_is_a_new_conflict(self):
        before=self.tracker.observe();self.tracker.begin_own()
        self.scene.value='own';self.tracker.notify()
        after=self.tracker.finish_own(before['scene_id'])
        self.assertNotEqual(before['revision'],after['revision'])
        self.tracker.notify()
        self.assertNotEqual(after['revision'],self.tracker.observe(before['scene_id'])['revision'])
        self.scenes.clear()
        with self.assertRaisesRegex(ValueError,'SCENE_NOT_FOUND'):self.tracker.observe(before['scene_id'])

class PrivateHTTP(unittest.TestCase):
    def setUp(self):
        import types,threading,json
        from unittest.mock import patch
        package=types.ModuleType('s3_http_bridge');package.__path__=[str(ROOT)]
        bpy=types.ModuleType('bpy');bpy.app=types.SimpleNamespace(background=True)
        registry=types.ModuleType(package.__name__+'.tools');registry.TOOLS={};registry.list_tools=lambda:[]
        contract=types.ModuleType(registry.__name__+'.contract');contract._error=lambda *a:{}
        self.patcher=patch.dict(sys.modules,{package.__name__:package,'bpy':bpy,registry.__name__:registry,contract.__name__:contract,
              package.__name__+'.prefs':types.ModuleType(package.__name__+'.prefs')})
        self.patcher.start();self.addCleanup(self.patcher.stop)
        self.server=__import__('importlib').import_module(package.__name__+'.server')
        self.auth=__import__('importlib').import_module(package.__name__+'.principal_auth')
        self.auth.AUTHORITY=self.auth.Authority('owner-token')
        self.server.STATE['token']='owner-token'
        self.server.health=lambda:{'host_epoch':self.auth.AUTHORITY.host_epoch,'ok':True}
        self.http=self.server._Server(('127.0.0.1',0),self.server.Handler)
        self.server.STATE['port']=self.http.server_port
        self.thread=threading.Thread(target=self.http.serve_forever);self.thread.start()
        self.addCleanup(self.close)
    def close(self):
        self.http.shutdown();self.http.server_close();self.thread.join(3);self.assertFalse(self.thread.is_alive())
    def request(self,credential,path):
        import http.client,json
        connection=http.client.HTTPConnection('127.0.0.1',self.http.server_port,timeout=2)
        try:
            connection.request('GET',path,headers={'Authorization':'Bearer '+credential,'X-Blender-AI-Host-Epoch':self.auth.AUTHORITY.host_epoch})
            response=connection.getresponse();return response.status,response.read()
        finally:connection.close()
    def test_weak_credential_health_and_call_ownership_cannot_use_client_labels(self):
        from unittest.mock import patch
        issued=self.auth.AUTHORITY.grant('reader')
        self.assertEqual(self.request(issued['credential'],'/health')[0],200)
        with patch.object(self.server.execution,'status',return_value={'creator':{'principal_id':'another-principal'},'status':'running'}):
            self.assertEqual(self.request(issued['credential'],'/calls/'+'a'*32)[0],404)
        self.auth.AUTHORITY.revoke(issued['principal_id'])
        self.assertEqual(self.request(issued['credential'],'/health')[0],403)

if __name__=='__main__':unittest.main()
