"""Root changes require local and durable quiescence without holding family locks."""
import importlib
import json
from pathlib import Path
import sys
import threading
import types
import unittest
from unittest.mock import patch
from test_shared_gpu_scheduler import SharedScheduler,PACKAGE

config=importlib.import_module(PACKAGE+'.gpu_config')
heavy=importlib.import_module(PACKAGE+'.heavy_admission')
_setup=SharedScheduler.setUp;_cleanup=SharedScheduler.tearDown;_owner=SharedScheduler.owner
del SharedScheduler


class Reconfigure(unittest.TestCase):
    owner=_owner
    def setUp(self):
        _setup(self)
        self.previous=config._STATE
        self.path=Path(self.temp.name)/'config'/config.FILENAME;self.path.parent.mkdir()
        self.path.write_text(json.dumps({'version':1,'shared_gpu_root':str(self.root)}))
        owner=self.owner()
        self.authority=heavy.Authority.local();self.authority.configure_shared(self.a,owner.identity)
        config._STATE={'path':self.path,'raw':str(self.root),'scheduler':self.a,'owner':types.SimpleNamespace(identity=owner.identity),
                       'authority':self.authority,'prior':None,'error':None,'join_failed':None,'configured':True}
        self.slots=types.SimpleNamespace(MANAGER=None,CHILD=None,INITIALIZATION_ERROR=None)
        self.modules=patch.dict(sys.modules,{PACKAGE+'.slots':self.slots});self.modules.start()
        self.path_patch=patch.object(config,'config_path',return_value=self.path);self.path_patch.start()
        self.target=str(Path(self.temp.name)/'next-gpu')
    def tearDown(self):
        config._STATE=self.previous;self.path_patch.stop();self.modules.stop();_cleanup(self)
    def assert_original(self):self.assertEqual(json.loads(self.path.read_text())['shared_gpu_root'],str(self.root))
    def test_publishing_local_head_blocks_change_before_global_enqueue(self):
        nonce='4'*32;self.authority.enqueue('coordinator',nonce,'old-root-publication')
        paused=threading.Event();resume=threading.Event();results=[];errors=[]
        original=self.a.recover_all
        def delayed():paused.set();self.assertTrue(resume.wait(5));return original()
        def publish():
            try:results.append(self.authority.grant('coordinator',nonce))
            except Exception as exc:errors.append(exc)
        with patch.object(self.a,'recover_all',delayed):
            thread=threading.Thread(target=publish);thread.start()
            try:
                self.assertTrue(paused.wait(5))
                with self.assertRaisesRegex(ValueError,'GPU_BUSY'):config.set_root(self.target)
                self.assert_original()
            finally:resume.set();thread.join(timeout=5)
        self.assertFalse(thread.is_alive());self.assertFalse(errors);self.assertTrue(results[0]['granted'])
        self.authority.withdraw('coordinator',nonce)
    def test_any_retained_idle_managed_slot_blocks_root_change(self):
        self.slots.MANAGER=types.SimpleNamespace(active={'retained-slot':object()},authority=heavy.Authority.local(),cleanup_tasks={})
        with self.assertRaisesRegex(ValueError,'GPU_BUSY'):config.set_root(self.target)
        self.assert_original()
    def test_failed_join_without_owner_has_domain_error_and_preserves_root(self):
        config._STATE['owner']=None;config._STATE['join_failed']='GPU_PRIOR_INVENTORY_INCOMPLETE'
        with self.assertRaisesRegex(ValueError,'GPU_ROOT_CHANGE_BLOCKED'):config.set_root(self.target)
        self.assert_original()
    def test_new_local_enqueue_during_global_check_cannot_publish_or_switch(self):
        paused=threading.Event();resume=threading.Event();errors=[]
        def global_check(*args):
            self.assertFalse(self.authority.lock._is_owned());paused.set();self.assertTrue(resume.wait(5));return False
        def change():
            try:config.set_root(self.target)
            except Exception as exc:errors.append(exc)
        with patch.object(self.a,'family_busy',global_check):
            thread=threading.Thread(target=change);thread.start()
            try:
                self.assertTrue(paused.wait(5));nonce='5'*32
                self.authority.enqueue('coordinator',nonce,'racing-new-head')
                with self.assertRaisesRegex(ValueError,'RECONFIGURING'):self.authority.grant('coordinator',nonce)
            finally:resume.set();thread.join(timeout=5)
        self.assertFalse(thread.is_alive());self.assertEqual(len(errors),1);self.assertIn('GPU_BUSY',str(errors[0]));self.assert_original()
        self.authority.withdraw('coordinator',nonce)
    def test_quiescent_change_persists_next_root_but_process_remains_pinned(self):
        config.set_root(self.target)
        self.assertEqual(json.loads(self.path.read_text())['shared_gpu_root'],self.target)
        self.assertEqual(config._STATE['scheduler'].root,self.root)
        with self.assertRaisesRegex(ValueError,'RESTART_REQUIRED'):config.require()
    def test_unresolved_local_journal_checks_run_outside_family_mutex(self):
        authority=heavy.Authority.local()
        def unresolved():
            self.assertFalse(authority.lock._is_owned())
            return [{'state':'ownership_unknown'}]
        self.slots.MANAGER=types.SimpleNamespace(active={},authority=authority,cleanup_tasks={},unresolved=unresolved,jobs=lambda:[])
        with self.assertRaisesRegex(ValueError,'GPU_ROOT_CHANGE_BLOCKED'):config.set_root(self.target)
        self.assert_original()


if __name__=='__main__':unittest.main()
