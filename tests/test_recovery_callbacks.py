"""CPU callback barriers: actual scheduler receipts, original live CPU worker, no Blender/GPU."""
import hashlib
import importlib
import threading
import unittest
from unittest.mock import patch

import test_recovery as fixtures
import test_agent_slots as slot_fixtures
from test_recovery import owned_cpu_worker, tree


class RecoveryCallbacks(unittest.TestCase):
    # Reuse fixture composition only, never inherit the existing test cases.
    setUp = fixtures.SlotEvidence.setUp
    cached_manager = fixtures.SlotEvidence.cached_manager
    owned_manager = fixtures.SlotEvidence.owned_manager

    def fixture(self, terminal=True, activate=True):
        slot_fixtures.Lifecycle._load_jobs_without_native_renderer(self)
        manager = self.owned_manager()
        self.gpu_config._STATE["error"] = None
        owned, _ = owned_cpu_worker(self)
        owned.update(phase='ready', stop_at=None, publishing=False)
        manager.active[self.identifier] = owned
        self.record.update(state='ready', slot_owner_principal_id=self.owner_id)
        self.db.write(self.record)
        worker = importlib.import_module(self.slots.__package__ + '.gpu_worker')
        life = self.life.open('r+b', buffering=0)
        self.addCleanup(life.close)
        worker._lock(life)
        authority = self.slots.heavy_admission.Authority(lambda *args: None)
        def close_authority():
            authority.close()
            self.assertFalse(authority.thread.is_alive(), 'own authority listener thread leaked')
        self.addCleanup(close_authority)
        def close_cpu():
            if owned['process'].poll() is None:
                owned['process'].stdin.write(b'exit\n'); owned['process'].stdin.flush()
            owned['process'].wait(timeout=5); owned['reader'].join(timeout=5)
            self.assertFalse(owned['reader'].is_alive())
            self.assertEqual(owned['process'].returncode, 0)
        self.addCleanup(close_cpu)
        authority.add(self.identifier)
        authority.configure_shared(self.scheduler, self.owner)
        authority.register_shared_owner(self.identifier, self.owner)
        manager.authority = authority
        self.job, self.nonce = 'f'*32, '1'*32
        row = dict(job_id=self.job, slot_id=self.identifier, nonce=self.nonce,
                   state='queued', principal_id=self.owner_id)
        manager.write_job(row)
        authority.enqueue(self.identifier, self.nonce, self.job)
        first = manager.job_control(self.identifier, 'job_grant', {'job_id':self.job, 'nonce':self.nonce})
        self.assertTrue(first['granted'], first)
        self.ticket = first['execution']
        if activate:
            self.assertTrue(self.scheduler.activate(self.ticket)['entered'])
        if terminal:
            self.scheduler.finish(self.ticket)
        return manager, owned

    def recover(self, manager):
        preview = self.recovery.recovery_preview('slot_job', self.job)
        self.assertTrue(preview['eligible'], preview)
        receipt = self.recovery.recovery_apply(preview['preview'], preview['preview_digest'])
        self.assertEqual(receipt['payload']['state'], 'resolved_retained')
        return receipt

    def callback(self, function, boundary, during):
        ready, release = threading.Event(), threading.Event()
        values, errors = [], []
        def barrier(*args, **kwargs):
            result = boundary(*args, **kwargs)
            ready.set()
            if not release.wait(5):
                raise AssertionError('callback barrier timed out')
            return result
        def run():
            try: values.append(function(barrier))
            except BaseException as exc: errors.append(exc)
        thread = threading.Thread(target=run, name='D-callback-barrier')
        thread.start()
        try:
            self.assertTrue(ready.wait(5), errors)
            during()
        finally:
            release.set(); thread.join(timeout=5)
        self.assertFalse(thread.is_alive(), 'own callback thread still alive')
        return values, errors

    def retained_unchanged(self, manager, owned, before):
        self.assertEqual(tree(self.db.root), before)
        self.assertIsNone(owned['process'].poll(), 'task recovery retired live owner')
        self.assertFalse(owned['publishing'])
        self.assertTrue(manager._recovery_covered('slot_job', manager.read_job(self.job)))

    def test_job_complete_hash_barrier_retains_exact_source_artifact_and_receipt_and_next_grant(self):
        manager, owned = self.fixture()
        other = {'owner':self.identifier, 'nonce':'2'*32, 'job_id':'6'*32, 'epoch':manager.authority.epoch}
        manager.authority.enqueue(other['owner'], other['nonce'], other['job_id'])
        directory = self.db.directory(self.identifier) / ('render-' + self.job)
        directory.mkdir(parents=True)
        artifact = directory / 'own.bin'; artifact.write_bytes(b'own-artifact')
        payload = {'job_id':self.job, 'nonce':self.nonce,
                   'result':{'artifacts':[{'path':str(artifact), 'sha256':hashlib.sha256(artifact.read_bytes()).hexdigest()}]}}
        sha = self.slots.sha; saved = {}
        def boundary(path):
            self.assertFalse(manager.lock._is_owned(), 'artifact hash under family mutex')
            return sha(path)
        def invoke(barrier):
            with patch.object(self.slots, 'sha', side_effect=barrier):
                return manager.job_control(self.identifier, 'job_complete', payload)
        def commit():
            self.assertEqual(manager.authority.lease, {'owner':self.identifier, 'nonce':self.nonce})
            self.recover(manager)
            self.assertEqual(manager.authority.queue, [other])
            self.assertIsNone(manager.authority.lease)
            # Heartbeats change the parent record, not committed task lineage.
            manager.heartbeat(self.identifier, 20, self.owner_id)
            manager._refresh_recovery_overlay()
            self.assertTrue(manager._recovery_resolved('slot_job', manager.read_job(self.job)))
            saved['tree'] = tree(self.db.root)
        values, errors = self.callback(invoke, boundary, commit)
        self.assertEqual(errors, []); self.assertEqual(values[0]['resolution_state'], 'resolved_retained')
        self.retained_unchanged(manager, owned, saved['tree'])
        # A different queued job remains local; remove only that test ticket through its
        # real withdrawal, then submit/grant the next actual typed slot task.
        manager.authority.withdraw(self.identifier, other['nonce'])
        response = manager.job_control(self.identifier, 'job_submit',
            {'principal_id':self.owner_id, 'operation_key':'next-real-job', 'spec':{'views':[]}})
        new_job = response['job']['job_id']
        grant = manager.job_control(self.identifier, 'job_grant', {'job_id':new_job, 'nonce':response['nonce']})
        self.assertTrue(grant['granted'], grant)
        self.assertEqual(tree(directory), {'own.bin':b'own-artifact'})
        self.assertIsNone(owned['process'].poll())

    def shared_boundary(self, action, raises):
        manager, owned = self.fixture()
        original = getattr(manager.authority, 'withdraw' if action=='job_cancel' else 'grant')
        saved = {}
        def boundary(*args, **kwargs):
            self.assertFalse(manager.lock._is_owned(), 'global IO under family mutex')
            return original(*args, **kwargs)
        def invoke(barrier):
            def global_call(*args, **kwargs):
                result = barrier(*args, **kwargs)
                if raises: raise ValueError('injected failure after actual global IO')
                return result
            with patch.object(manager.authority, 'withdraw' if action=='job_cancel' else 'grant', side_effect=global_call):
                payload = {'job_id':self.job, 'nonce':self.nonce, 'principal_id':self.owner_id}
                return manager.job_control(self.identifier, action, payload)
        def commit():
            self.recover(manager)
            with patch.object(self.recovery, '_read_receipt', side_effect=ValueError('injected corrupt refresh after commit')):
                manager._refresh_recovery_overlay()
            self.assertEqual(manager.recovery_resolutions, {})
            self.assertTrue(manager._recovery_covered('slot_job', manager.read_job(self.job)))
            saved['tree'] = tree(self.db.root)
        values, errors = self.callback(invoke, boundary, commit)
        self.assertEqual(errors, []); self.assertEqual(values[0]['resolution_state'], 'resolved_retained')
        self.retained_unchanged(manager, owned, saved['tree'])

    def test_shared_grant_success_after_actual_global_io_retains(self): self.shared_boundary('job_grant', False)
    def test_shared_grant_error_after_actual_global_io_retains(self): self.shared_boundary('job_grant', True)
    def test_shared_withdraw_success_after_actual_global_io_retains(self): self.shared_boundary('job_cancel', False)
    def test_shared_withdraw_error_after_actual_global_io_retains(self): self.shared_boundary('job_cancel', True)

    def test_shared_reconcile_cancel_io_then_committed_recovery_retains(self):
        manager, owned = self.fixture(terminal=False, activate=False)
        saved = {}; original_grant = manager.authority.grant; original_cancel = self.scheduler.cancel
        # Actual granted ticket becomes stale through a concurrent local cancel flag.
        def stale_grant(*args, **kwargs):
            decision = original_grant(*args, **kwargs)
            self.assertTrue(decision['granted'])
            with manager.lock:
                row = manager.read_job(self.job); row['cancel_requested'] = True; manager.write_job(row)
            return decision
        def boundary(ticket):
            self.assertFalse(manager.lock._is_owned(), 'reconcile global IO under family mutex')
            result = original_cancel(ticket); self.assertEqual(result['state'], 'cancelled')
            return result
        def invoke(barrier):
            with patch.object(manager.authority, 'grant', side_effect=stale_grant), patch.object(self.scheduler, 'cancel', side_effect=barrier):
                return manager.job_control(self.identifier, 'job_grant', {'job_id':self.job, 'nonce':self.nonce})
        def commit():
            self.recover(manager); saved['tree'] = tree(self.db.root)
        values, errors = self.callback(invoke, boundary, commit)
        self.assertEqual(errors, []); self.assertEqual(values[0]['resolution_state'], 'resolved_retained')
        self.retained_unchanged(manager, owned, saved['tree'])



    def test_job_complete_hash_boundary_requires_exact_record_cas(self):
        manager, owned = self.fixture()
        directory = self.db.directory(self.identifier) / ('render-' + self.job)
        directory.mkdir(parents=True)
        artifact = directory / 'own.bin'; artifact.write_bytes(b'CAS-artifact')
        payload = {'job_id':self.job, 'nonce':self.nonce, 'result':{'artifacts':[
            {'path':str(artifact), 'sha256':hashlib.sha256(artifact.read_bytes()).hexdigest()}]}}
        saved = {}; sha = self.slots.sha
        def invoke(barrier):
            with patch.object(self.slots, 'sha', side_effect=barrier):
                return manager.job_control(self.identifier, 'job_complete', payload)
        def progress():
            manager.job_control(self.identifier, 'job_progress', {'job_id':self.job, 'nonce':self.nonce, 'progress':{'done':3}})
            saved['tree'] = tree(self.db.root)
        values, errors = self.callback(invoke, sha, progress)
        self.assertEqual(values, []); self.assertEqual(len(errors), 1)
        self.assertRegex(str(errors[0]), 'JOB_COMPLETION_STALE')
        self.assertEqual(tree(self.db.root), saved['tree'])
        self.assertFalse(owned['publishing']); self.assertIsNone(owned['process'].poll())

    def shared_record_cas(self, raises):
        manager, owned = self.fixture()
        original = manager.authority.grant; saved = {}
        def invoke(barrier):
            def global_call(*args, **kwargs):
                result = barrier(*args, **kwargs)
                if raises: raise ValueError('injected global IO failure')
                return result
            with patch.object(manager.authority, 'grant', side_effect=global_call):
                return manager.job_control(self.identifier, 'job_grant', {'job_id':self.job, 'nonce':self.nonce})
        def progress():
            manager.job_control(self.identifier, 'job_progress', {'job_id':self.job, 'nonce':self.nonce, 'progress':{'done':1}})
            saved['tree'] = tree(self.db.root)
        values, errors = self.callback(invoke, original, progress)
        if raises:
            self.assertEqual(len(errors), 1); self.assertIsInstance(errors[0], ValueError)
        else:
            self.assertEqual(errors, []); self.assertFalse(values[0]['granted'])
        self.assertEqual(tree(self.db.root), saved['tree'], 'post-IO callback overwrote newer record CAS')
        self.assertIsNone(owned['process'].poll())

    def test_shared_success_requires_exact_record_cas_after_global_io(self): self.shared_record_cas(False)
    def test_shared_error_requires_exact_record_cas_after_global_io(self): self.shared_record_cas(True)

    def test_shared_reconcile_requires_exact_record_cas_after_cancel_io(self):
        manager, owned = self.fixture(terminal=False, activate=False)
        original_grant = manager.authority.grant; original_cancel = self.scheduler.cancel; saved = {}
        def stale_grant(*args, **kwargs):
            decision = original_grant(*args, **kwargs)
            with manager.lock:
                row = manager.read_job(self.job); row['cancel_requested'] = True; manager.write_job(row)
            return decision
        def invoke(barrier):
            with patch.object(manager.authority, 'grant', side_effect=stale_grant), patch.object(self.scheduler, 'cancel', side_effect=barrier):
                return manager.job_control(self.identifier, 'job_grant', {'job_id':self.job, 'nonce':self.nonce})
        def progress():
            manager.job_control(self.identifier, 'job_progress', {'job_id':self.job, 'nonce':self.nonce, 'progress':{'done':2}})
            saved['tree'] = tree(self.db.root)
        values, errors = self.callback(invoke, original_cancel, progress)
        self.assertEqual(errors, []); self.assertFalse(values[0]['granted'])
        self.assertEqual(tree(self.db.root), saved['tree'], 'reconcile overwrote newer exact record')
        self.assertIsNone(owned['process'].poll())


if __name__ == '__main__': unittest.main()
