"""Portable shared scheduler gates. Never imports bpy or executes GPU work."""
import importlib
import json
import os
from pathlib import Path
import tempfile
import types
import sys
import unittest
import subprocess
import threading
import queue

TOOLS=Path(__file__).resolve().parents[1]/"addon/blender_ai_bridge/tools"
PACKAGE="_bridge_shared_gpu_tests"
if PACKAGE not in sys.modules:
    package=types.ModuleType(PACKAGE);package.__path__=[str(TOOLS)];sys.modules[PACKAGE]=package
scheduler=importlib.import_module(PACKAGE+".gpu_scheduler")
worker=importlib.import_module(PACKAGE+".gpu_worker")


def record_owned_exit(process, reader=None):
    path=os.environ.get('BRIDGE_GPU_TEST_LEDGER')
    if path:
        value={'pid':process.pid,'exit_code':process.returncode,'wait_completed':process.poll() is not None,'drainer_closed':reader is None or not reader.is_alive()}
        with Path(path).open('a',encoding='utf-8') as handle:handle.write(json.dumps(value)+'\n')


class SharedScheduler(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix="shared-gpu-test-",dir=r"F:\Temp")
        self.root=Path(self.temp.name)/"gpu"
        self.a=scheduler.Scheduler(self.root)
        self.b=scheduler.Scheduler(self.root)
        self.owners=[]

    def tearDown(self):
        for owner in self.owners: owner.close()
        self.temp.cleanup()

    def owner(self,family="family-a"):
        code = "import sys,json; from test_shared_gpu_scheduler import scheduler,worker; owner=worker.LifetimeOwner(scheduler.Scheduler(sys.argv[1]),sys.argv[2]); print(json.dumps(owner.identity),flush=True); sys.stdin.readline()"
        env=dict(os.environ,TEMP=r"F:\Temp",TMP=r"F:\Temp",PYTHONDONTWRITEBYTECODE="1")
        process=subprocess.Popen([sys.executable,"-u","-c",code,str(self.root),family],cwd=Path(__file__).parent,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        lines=queue.Queue()
        def drain():
            for line in process.stdout: lines.put(line)
            process.stdout.close()
        reader=threading.Thread(target=drain);reader.start()
        class Owned:
            identity=None
            def close(self):
                if getattr(self,"recorded",False):return
                if process.poll() is None:
                    process.stdin.write(b"exit\n");process.stdin.flush()
                process.wait(timeout=15);reader.join(timeout=5)
                process.stdin.close()
                if reader.is_alive(): raise AssertionError("owned drainer still alive")
                record_owned_exit(process,reader);self.recorded=True
        result=Owned();self.owners.append(result)
        first=lines.get(timeout=15)
        try: result.identity=json.loads(first)
        except Exception: raise AssertionError(first.decode("utf8","replace"))
        return result

    def ticket(self,owner,task="task-a",nonce=None):
        return self.a.enqueue(owner.identity,task,nonce=nonce)

    def test_independent_clients_fifo_and_activate_once(self):
        a=self.owner();b=self.owner("family-b")
        x=self.ticket(a);y=self.b.enqueue(b.identity,"task-b")
        self.assertTrue(self.a.offer(x)["offered"])
        self.assertFalse(self.b.offer(y)["offered"])
        self.assertTrue(self.a.activate(x)["entered"])
        self.assertFalse(self.b.activate(x)["entered"])
        self.assertFalse(self.b.offer(y)["offered"])
        self.a.finish(x)
        self.assertTrue(self.b.offer(y)["offered"])

    def test_cancel_queued_and_offered_rejects_late_activation(self):
        for stage in ("queued","offered"):
            owner=self.owner(stage);ticket=self.ticket(owner,stage)
            if stage=="offered": self.a.offer(ticket)
            self.a.cancel(ticket)
            self.assertFalse(self.a.activate(ticket)["entered"])
            self.assertEqual(self.b.enqueue(owner.identity,stage,nonce=ticket["reservation_nonce"]),ticket)
            self.assertFalse(self.b.offer(ticket)["offered"])

    def test_running_cancel_and_no_ttl_release(self):
        owner=self.owner();ticket=self.ticket(owner)
        self.a.offer(ticket);self.a.activate(ticket);self.a.cancel(ticket)
        self.assertEqual(self.a.status(ticket)["state"],"cancel_requested")
        other=self.ticket(self.owner("other"),"other")
        self.assertFalse(self.b.offer(other)["offered"])
        self.a.finish(ticket);self.assertTrue(self.b.offer(other)["offered"])

    def test_live_lifetime_blocks_recovery_and_exit_unblocks(self):
        owner=self.owner();ticket=self.ticket(owner)
        self.a.offer(ticket);self.a.activate(ticket)
        self.assertFalse(self.b.recover(owner.identity)["exit_proven"])
        owner.close()
        self.assertTrue(self.b.recover(owner.identity)["exit_proven"])
        self.assertEqual(self.a.status(ticket)["state"],"exit_proven")
        self.assertFalse(self.a.activate(ticket)["entered"])

    def test_malformed_ledger_fails_closed(self):
        (self.root/"ledger.json").write_text("{}")
        with self.assertRaises(ValueError): self.b.health()

    def test_root_replaced_or_transaction_lock_replaced_fails_closed(self):
        lock=self.root/".transaction/.coordinator-lock"
        lock.rename(lock.with_suffix(".old"));lock.write_bytes(b"0")
        with self.assertRaises(ValueError): self.a.health()

    def test_archive_full_preserves_tombstones(self):
        tiny=scheduler.Scheduler(self.root,archive_limit=2)
        owner=self.owner();ticket=self.ticket(owner)
        tiny.cancel(ticket)
        with self.assertRaisesRegex(ValueError,"ARCHIVE_FULL"):
            tiny.enqueue(owner.identity,"new-task")
        self.assertFalse(tiny.activate(ticket)["entered"])

    def test_unregistered_or_retired_owner_cannot_enqueue(self):
        with self.assertRaises(ValueError): self.a.enqueue({"family_epoch":"x","worker_epoch":"y"},"bad")
        owner=self.owner();owner.close();self.a.recover(owner.identity)
        with self.assertRaises(ValueError): self.a.enqueue(owner.identity,"late")


if __name__=="__main__": unittest.main()
