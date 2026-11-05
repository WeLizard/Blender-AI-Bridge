"""Actual S2 private control uses principal authority; no child process or bpy effects."""
import ast
import importlib
import json
from pathlib import Path
import sys
import threading
import types
import unittest
from unittest.mock import patch
from test_agent_slots import Lifecycle
_setup=Lifecycle.setUp
del Lifecycle

class ChildControl(unittest.TestCase):
    setUp=_setup
    def manager(self):
        manager=self.slots.Manager.__new__(self.slots.Manager)
        manager.db=self.db;manager.lock=threading.RLock()
        slot='a'*32;job='b'*32
        issued=self.fixture_auth.AUTHORITY.delegate(self.fixture_principal,slot)
        manager.active={slot:{'process':types.SimpleNamespace(poll=lambda:None),'delegated_auth':issued}}
        manager.authority=types.SimpleNamespace(shared=None)
        self.db.write({'slot_id':slot,'state':'ready','slot_owner_client_key':'same-label','slot_owner_principal_id':self.owner_id,
                       'host_epoch':'child-host','port':1234,'instance_id':'child-instance'})
        manager.write_job({'job_id':job,'slot_id':slot,'state':'completed','principal_id':self.owner_id,'client_key':'same-label','nonce':'c'*32})
        return manager,slot,job,issued
    def module(self):
        package=sys.modules[self.slots.__package__]
        jobs=types.ModuleType(self.slots.__package__+'.slot_jobs');jobs.TERMINAL={'completed','cancelled','crashed','failed'}
        return patch.dict(sys.modules,{jobs.__name__:jobs}),patch.object(package,'slot_jobs',jobs,create=True)
    def test_bound_child_parent_validation_is_outside_family_lock_and_revoke_blocks_new_control(self):
        manager,slot,job,issued=self.manager();validate=self.fixture_auth.AUTHORITY.validate
        def checked(principal):
            self.assertFalse(manager.lock._is_owned());return validate(principal)
        modules,attribute=self.module()
        with modules,attribute,patch.object(self.fixture_auth.AUTHORITY,'validate',side_effect=checked):
            self.assertTrue(manager.control(slot,'auth_validate',{'principal_id':issued['principal_id'],'credential_epoch':issued['credential_epoch']})['valid'])
            with self.assertRaisesRegex(ValueError,'CREDENTIAL_REVOKED'):
                manager.control(slot,'auth_validate',{'principal_id':'forged','credential_epoch':issued['credential_epoch']})
            self.assertEqual(manager.control(slot,'job_status',{'job_id':job,'principal_id':self.owner_id})['job']['state'],'completed')
            self.fixture_auth.AUTHORITY.revoke(self.fixture_principal['principal_id'])
            with patch.object(manager,'job_control',side_effect=AssertionError('revoked parent reached job effects')):
                with self.assertRaisesRegex(ValueError,'CREDENTIAL_REVOKED'):manager.control(slot,'job_grant',{'job_id':job,'nonce':'c'*32})
    def test_same_client_label_never_authorizes_job_control_or_private_credential_delivery(self):
        manager,slot,job,issued=self.manager();actor=sys.modules[self.slots.__package__.rsplit('.',1)[0]+'.client_context']
        source=ast.parse((Path(__file__).resolve().parents[1]/'addon/blender_ai_bridge/tools/slot_jobs.py').read_text())
        node=next(n for n in source.body if isinstance(n,ast.FunctionDef) and n.name=='_actor_payload')
        namespace={'client_context':actor};exec(compile(ast.Module(body=[node],type_ignores=[]),'actual_principal_payload','exec'),namespace)
        competitor=self.fixture_auth.AUTHORITY.authenticate(self.fixture_auth.AUTHORITY.grant('writer')['credential'])
        modules,attribute=self.module()
        with modules,attribute,self.fixture_auth.scope(competitor),patch.object(actor,'owner_key',side_effect=self.fixture_auth.owner_id):
            payload=namespace['_actor_payload']({'job_id':job,'principal_id':self.owner_id})
            self.assertNotEqual(payload['principal_id'],self.owner_id)
            with self.assertRaisesRegex(ValueError,'JOB_OWNER_MISMATCH'):manager.job_control(None,'job_status',payload)
            with self.assertRaisesRegex(ValueError,'SLOT_OWNER_MISMATCH'):manager.private_child_credential(competitor,slot)
        private=manager.private_child_credential(self.fixture_principal,slot)
        self.assertEqual(private['credential'],issued['credential'])
        self.assertNotIn(issued['credential'],json.dumps(self.slots._public(self.db.read(slot)))+json.dumps(manager.public_job(manager.read_job(job))))

if __name__=='__main__':unittest.main()
