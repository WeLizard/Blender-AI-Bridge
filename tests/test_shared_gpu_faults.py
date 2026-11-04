"""Portable fail-closed config, commit-loss and family publication race gates."""
import importlib
import json
import os
from pathlib import Path
import threading
import types
import time
import unittest
from unittest.mock import patch
from test_shared_gpu_scheduler import SharedScheduler,PACKAGE,scheduler,worker

heavy=importlib.import_module(PACKAGE+".heavy_admission")
config=importlib.import_module(PACKAGE+".gpu_config")


class Config(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp=tempfile.TemporaryDirectory(prefix="shared-config-",dir=r"F:\Temp")
        self.path=Path(self.temp.name)/config.FILENAME
        self.previous=config._STATE;config._STATE=None
        self.env=patch.dict(os.environ,{},clear=True);self.env.start()
    def tearDown(self):
        config._STATE=self.previous;self.env.stop();self.temp.cleanup()
    def test_default_missing_and_default_empty_are_disabled(self):
        config.initialize(self.path);self.assertIsNone(config.require())
        config._STATE=None
        self.path.write_text(json.dumps({"version":1,"shared_gpu_root":""}))
        config.initialize(self.path);self.assertIsNone(config.require())
    def test_explicit_empty_env_corrupt_config_and_relative_root_are_blocked(self):
        for value in ("", "relative"):
            config._STATE=None;os.environ[config.ENV]=value
            config.initialize(self.path)
            with self.assertRaisesRegex(ValueError,"BLOCKED"): config.require()
        os.environ.pop(config.ENV);config._STATE=None;self.path.write_text("{}")
        config.initialize(self.path)
        with self.assertRaisesRegex(ValueError,"BLOCKED"): config.require()
    def test_changed_config_is_sticky_even_if_restored(self):
        config.initialize(self.path)
        self.path.write_text(json.dumps({"version":1,"shared_gpu_root":str(self.path.parent/'new')}))
        with self.assertRaisesRegex(ValueError,"CHANGED"): config.require()
        self.path.unlink()
        with self.assertRaisesRegex(ValueError,"BLOCKED"): config.require()
    def test_overlap_is_bidirectional_and_sibling_is_allowed(self):
        a=self.path.parent/'gpu'
        for b in (a,a/'nested',a.parent):
            with self.assertRaisesRegex(ValueError,"overlap"): config.validate_overlap(str(a),str(b))
        config.validate_overlap(str(a),str(a.parent/'slot'))


class _Fixture:
    setUp=SharedScheduler.setUp
    tearDown=SharedScheduler.tearDown
    owner=SharedScheduler.owner
    ticket=SharedScheduler.ticket

del SharedScheduler


class Faults(_Fixture,unittest.TestCase):
    def test_lost_commit_each_stage_is_durable_without_second_entry(self):
        owner=self.owner();nonce="1"*32
        original=scheduler.atomic
        def lose(call):
            armed=[True]
            def commit(path,value):
                original(path,value)
                if Path(path).name=="ledger.json" and armed[0]:
                    armed[0]=False;raise TimeoutError("lost after commit")
            with patch.object(scheduler,"atomic",commit):
                with self.assertRaises(TimeoutError): call()
        lose(lambda:self.a.enqueue(owner.identity,"lost",nonce=nonce))
        ticket=self.a.enqueue(owner.identity,"lost",nonce=nonce)
        self.assertEqual(self.a.status(ticket)["state"],"queued")
        lose(lambda:self.a.offer(ticket));self.assertEqual(self.a.status(ticket)["state"],"offered")
        wrapper=worker.LifetimeOwner.__new__(worker.LifetimeOwner)
        wrapper.identity=owner.identity;wrapper.scheduler=self.a;wrapper._execution_lock=threading.Lock();wrapper._attempted=set()
        reached=[]
        lose(lambda:wrapper.run(ticket,lambda:reached.append("GPU")))
        self.assertEqual(reached,[])
        self.assertEqual(self.a.status(ticket)["state"],"running")
        with self.assertRaisesRegex(ValueError,"ALREADY_ATTEMPTED"): wrapper.run(ticket,lambda:reached.append("GPU"))
        lose(lambda:self.a.finish(ticket));self.assertEqual(self.a.status(ticket)["state"],"finished")
        self.assertFalse(self.a.activate(ticket)["entered"])
    def test_cancel_and_retire_archive_commit_loss_preserves_terminal_receipts(self):
        owner=self.owner();ticket=self.ticket(owner);self.a.offer(ticket)
        original=scheduler.atomic;armed=[True]
        def lose_archive(path,value):
            original(path,value)
            if Path(path).parent.name=='archive' and armed[0]:
                armed[0]=False;raise TimeoutError('lost archive receipt response')
        with patch.object(scheduler,'atomic',lose_archive):
            with self.assertRaises(TimeoutError):self.a.cancel(ticket)
        self.assertEqual(self.b.status(ticket)['state'],'cancelled')
        self.assertFalse(self.b.activate(ticket)['entered'])
        owner.close();armed[0]=True
        with patch.object(scheduler,'atomic',lose_archive):
            with self.assertRaises(TimeoutError):self.a.recover(owner.identity)
        self.assertTrue(self.b.recover(owner.identity)['exit_proven'])
        with self.assertRaisesRegex(ValueError,'NOT_ARMED'):self.b.enqueue(owner.identity,'late')

    def test_expiry_writes_tombstone_but_running_never_expires(self):
        owner=self.owner();ticket=self.ticket(owner)
        self.a.offer(ticket)
        with self.a.transaction() as value:
            next(iter(value["records"].values()))["expires_at"]=0
        self.assertEqual(self.a.status(ticket)["state"],"cancelled")
        self.assertFalse(self.a.activate(ticket)["entered"])
        running=self.ticket(owner,"running");self.a.offer(running);self.a.activate(running)
        with self.a.transaction() as value:
            next(iter(value["records"].values()))["expires_at"]=0
        self.assertEqual(self.a.status(running)["state"],"running")
    def test_missing_or_replaced_lifetime_file_is_not_exit_proof(self):
        owner=self.owner();ticket=self.ticket(owner);self.a.offer(ticket);self.a.activate(ticket);owner.close()
        path=self.root/'lifetimes'/(self.a.owner_key(owner.identity)+'.lock')
        old=path.with_suffix('.retained');path.rename(old)
        with self.assertRaisesRegex(ValueError,"MISSING"):self.a.recover(owner.identity)
        path.write_bytes(b"0")
        with self.assertRaisesRegex(ValueError,"REPLACED"):self.a.recover(owner.identity)
        self.assertEqual(self.a.status(ticket)["state"],"running")
    def test_unknown_root_and_pending_capacity_refuse_without_fallback(self):
        unknown=self.root.parent/'unknown';unknown.mkdir();(unknown/'foreign').write_text('preserve')
        with self.assertRaisesRegex(ValueError,"UNKNOWN"):scheduler.Scheduler(unknown)
        tiny=scheduler.Scheduler(self.root,pending_limit=1)
        owner=self.owner();tiny.enqueue(owner.identity,"first")
        with self.assertRaisesRegex(ValueError,"QUEUE_FULL"):tiny.enqueue(owner.identity,"second")


class Family(_Fixture,unittest.TestCase):
    def family(self,owner):
        authority=heavy.Authority.local();authority.capabilities['a']='private'
        authority.configure_shared(self.a,{"family_epoch":"coordinator","worker_epoch":"coordinator"})
        authority.register_shared_owner('a',owner.identity)
        nonce='2'*32;authority.enqueue('a',nonce,'task')
        return authority,nonce
    def publication(self,stage,retire=False):
        owner=self.owner();authority,nonce=self.family(owner)
        reached=threading.Event();resume=threading.Event();original=getattr(self.a,stage);first=[True];out=[];errors=[]
        def delayed(*args,**kwargs):
            result=original(*args,**kwargs)
            if first[0]:
                first[0]=False;reached.set();self.assertTrue(resume.wait(5))
            return result
        def grant():
            try:out.append(authority.grant('a',nonce))
            except Exception as exc:errors.append(exc)
        with patch.object(self.a,stage,delayed):
            thread=threading.Thread(target=grant);thread.start()
            try:
                self.assertTrue(reached.wait(5))
                # Global IO is pending, but local ping/status/cancel mutex stays free.
                started=time.monotonic()
                with authority.lock:self.assertEqual(authority.position('a',nonce)['position'],1)
                self.assertLess(time.monotonic()-started,0.1)
                self.assertTrue(authority.grant('a',nonce)['pending'])
                if retire:
                    with self.assertRaisesRegex(ValueError,"RETIRING"):authority.exited('a')
                else:self.assertTrue(authority.withdraw('a',nonce)['cancelled'])
            finally:resume.set();thread.join(timeout=5)
        self.assertFalse(thread.is_alive());self.assertFalse(errors)
        self.assertFalse(out[0]['granted'])
        self.assertIsNone(authority.lease)
    def test_cancel_after_enqueue_commit_before_offer_delivery(self):self.publication('enqueue')
    def test_cancel_after_offer_before_delivery(self):self.publication('offer')
    def test_retired_owner_during_offer_io_cannot_be_resurrected(self):self.publication('offer',retire=True)
    def test_expired_offer_reconciles_terminal_and_unblocks_family_head(self):
        authority,nonce=self.family(self.owner())
        first=authority.grant('a',nonce);self.assertTrue(first['granted'])
        with self.a.transaction() as document:
            next(iter(document['records'].values()))['expires_at']=0
        result=authority.grant('a',nonce)
        self.assertFalse(result['granted']);self.assertEqual(result['terminal'],'cancelled')
        self.assertEqual(authority.queue,[]);self.assertIsNone(authority.lease)
        authority.enqueue('a','3'*32,'next')
        self.assertTrue(authority.grant('a','3'*32)['granted'])
    def test_direct_claim_terminal_receipt_stops_polling(self):
        authority=types.SimpleNamespace(enqueue=lambda *args:None,
            grant=lambda *args:{'granted':False,'terminal':'cancelled'})
        with self.assertRaisesRegex(ValueError,'RESERVATION_TERMINAL'):
            with heavy.claim(authority=authority):self.fail('GPU entered')

    def test_shared_acquire_cannot_bypass_fifo(self):
        authority,nonce=self.family(self.owner())
        with self.assertRaisesRegex(ValueError,"FIFO_REQUIRED"):authority.acquire('a',nonce)


if __name__=="__main__":unittest.main()
