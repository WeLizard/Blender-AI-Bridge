"""Independent coordinator-process admission and direct completion CPU fixtures."""
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from test_shared_gpu_scheduler import scheduler,worker,record_owned_exit


def helper():
    import time
    if sys.argv[2]=="parent":
        from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):self.send_response(200);self.end_headers()
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever);thread.start()
        print(json.dumps({'port':server.server_port}),flush=True)
        sys.stdin.readline();server.shutdown();server.server_close();thread.join();return
    root=Path(sys.argv[2]);family=sys.argv[3]
    local=Path(sys.argv[4]);local.mkdir(exist_ok=True)
    engine=scheduler.Scheduler(root);owner=worker.process_owner(engine,family)
    if len(sys.argv)>5:
        import http.client
        connection=http.client.HTTPConnection("127.0.0.1",int(sys.argv[5]),timeout=0.25)
        try:
            connection.request("GET","/ready");connection.getresponse().read()
        except Exception as exc:
            print(json.dumps({"ready_failed":type(exc).__name__,"identity":owner.identity}),flush=True);return
        finally:connection.close()
    print(json.dumps({'identity':owner.identity}),flush=True)
    tickets={}
    for line in sys.stdin:
        command=json.loads(line)
        try:
            action=command['action'];task=command.get('task','task')
            if action=='exit':return
            if action=='enqueue':
                tickets[task]=engine.enqueue(owner.identity,task,nonce=command.get('nonce'));value={'queued':True}
            elif action=='offer':value=engine.offer(tickets[task])
            elif action=='run':
                def work():
                    print(json.dumps({'entered':task}),flush=True)
                    try:
                        # Tests control this bounded fake synchronous GPU function.
                        resume=json.loads(sys.stdin.readline())
                        if command.get('parent'):
                            import http.client
                            connection=http.client.HTTPConnection('127.0.0.1',command['parent'],timeout=0.25)
                            try:connection.request('GET','/callback');connection.getresponse().read()
                            finally:connection.close()
                        return {'executed':task}
                    finally:
                        (local/(task+'.restored')).write_text('restoration finally complete')
                value=owner.run(tickets[task],work)
            elif action=='reuse':
                again=worker.process_owner(engine,family)
                value={'same_owner':again is owner,'same_fd':again._handle.fileno()==owner._handle.fileno()}
            else:raise ValueError('unknown fixture action')
            print(json.dumps({'result':value}),flush=True)
        except Exception as exc:print(json.dumps({'error':type(exc).__name__+': '+str(exc)}),flush=True)


class Owned:
    def __init__(self,*args):
        env=dict(os.environ,TEMP=r'F:\Temp',TMP=r'F:\Temp',PYTHONDONTWRITEBYTECODE='1')
        self.process=subprocess.Popen([sys.executable,'-u',str(Path(__file__).resolve()),'--helper',*map(str,args)],env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
        self.lines=queue.Queue();self.closed=False
        def drain():
            for line in self.process.stdout:self.lines.put(line)
            self.process.stdout.close()
        self.reader=threading.Thread(target=drain);self.reader.start()
        try:self.ready=self.receive()
        except BaseException:
            self.close(terminate=True)
            raise
    def send(self,value):self.process.stdin.write(json.dumps(value).encode()+b'\n');self.process.stdin.flush()
    def receive(self):
        line=self.lines.get(timeout=15)
        try:return json.loads(line)
        except Exception:raise AssertionError(line.decode('utf8','replace'))
    def call(self,action,**kwargs):self.send({'action':action,**kwargs});return self.receive()
    def close(self,terminate=False):
        if self.closed:return
        try:
            if self.process.poll() is None:
                if terminate:self.process.terminate()
                else:
                    try:self.send({'action':'exit'})
                    except BrokenPipeError:pass
            self.process.wait(timeout=15)
        finally:
            if self.process.poll() is None:self.process.kill();self.process.wait(timeout=15)
            self.reader.join(timeout=5);self.process.stdin.close();self.closed=True
        if self.reader.is_alive():raise AssertionError('own drainer still alive')
        record_owned_exit(self.process,self.reader)


class Processes(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='shared-gpu-process-',dir=r'F:\Temp')
        self.base=Path(self.temp.name);self.root=self.base/'shared';self.children=[]
    def tearDown(self):
        for child in self.children:child.close()
        self.temp.cleanup()
    def child(self,family):
        result=Owned(self.root,family,self.base/family);self.children.append(result);return result
    def parent(self):
        result=Owned('parent');self.children.append(result);return result
    def test_two_independent_process_roots_fifo_one_running_and_duplicate_entry(self):
        a=self.child('project-a');b=self.child('project-b')
        a.call('enqueue',task='a');b.call('enqueue',task='b')
        self.assertTrue(a.call('offer',task='a')['result']['offered'])
        self.assertFalse(b.call('offer',task='b')['result']['offered'])
        a.send({'action':'run','task':'a'});self.assertEqual(a.receive(),{'entered':'a'})
        self.assertFalse(b.call('offer',task='b')['result']['offered'])
        a.send({'resume':True});self.assertEqual(a.receive()['result'],{'executed':'a'})
        self.assertTrue((self.base/'project-a/a.restored').is_file())
        self.assertIn('ALREADY_ATTEMPTED',a.call('run',task='a')['error'])
        self.assertTrue(b.call('offer',task='b')['result']['offered'])
        b.send({'action':'run','task':'b'});self.assertEqual(b.receive(),{'entered':'b'})
        b.send({'resume':True});self.assertEqual(b.receive()['result'],{'executed':'b'})
    def test_parent_failed_before_ready_cannot_create_gpu_entry(self):
        parent=self.parent();port=parent.ready['port'];parent.close()
        child=Owned(self.root,'before-ready',self.base/'before-ready',port);self.children.append(child)
        self.assertIn('ready_failed',child.ready)
        child.process.wait(timeout=15);child.close()
        engine=scheduler.Scheduler(self.root)
        self.assertTrue(engine.recover(child.ready['identity'])['exit_proven'])
        self.assertEqual(engine.health()['pending'],0)

    def test_parent_dead_after_activation_worker_finishes_direct_after_restoration(self):
        parent=self.parent();a=self.child('worker');b=self.child('other')
        a.call('enqueue',task='active');a.call('offer',task='active')
        a.send({'action':'run','task':'active','parent':parent.ready['port']});self.assertEqual(a.receive(),{'entered':'active'})
        parent.close()
        b.call('enqueue',task='other');self.assertFalse(b.call('offer',task='other')['result']['offered'])
        a.send({'resume':True});self.assertIn('error',a.receive())
        self.assertTrue((self.base/'worker/active.restored').is_file())
        self.assertTrue(b.call('offer',task='other')['result']['offered'])
    def test_parent_dead_after_offer_worker_exit_requires_technical_proof(self):
        parent=self.parent();a=self.child('worker');b=self.child('other')
        a.call('enqueue',task='offered');a.call('offer',task='offered');parent.close()
        engine=scheduler.Scheduler(self.root)
        self.assertFalse(engine.recover(a.ready['identity'])['exit_proven'])
        a.close()
        self.assertTrue(engine.recover(a.ready['identity'])['exit_proven'])
        b.call('enqueue',task='other');self.assertTrue(b.call('offer',task='other')['result']['offered'])
    def test_worker_exit_mid_function_unblocks_only_after_lifetime_proof(self):
        a=self.child('worker');b=self.child('other')
        a.call('enqueue',task='active');a.call('offer',task='active')
        a.send({'action':'run','task':'active'});a.receive()
        engine=scheduler.Scheduler(self.root)
        self.assertFalse(engine.recover(a.ready['identity'])['exit_proven'])
        a.close(terminate=True)
        self.assertFalse((self.base/'worker/active.restored').exists())
        b.call('enqueue',task='other');self.assertFalse(b.call('offer',task='other')['result']['offered'])
        self.assertTrue(engine.recover(a.ready['identity'])['exit_proven'])
        self.assertTrue(b.call('offer',task='other')['result']['offered'])
    def test_repeated_enable_reuses_same_process_lifetime_fd(self):
        a=self.child('worker')
        for _ in range(12):self.assertEqual(a.call('reuse')['result'],{'same_owner':True,'same_fd':True})


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='--helper':helper()
    else:unittest.main()
