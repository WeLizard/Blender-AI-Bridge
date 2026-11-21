"""Causal remediation gates, actual HTTP/registry/producer functions, CPU-only."""
import ast
import http.client
import inspect
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch,Mock
import test_s3_authority as authority
import test_s3_dispatch as dispatch
import test_render_job_ownership as legacy

class ScopeHost(unittest.TestCase):
    setUp=authority.PrivateHTTP.setUp
    close=authority.PrivateHTTP.close
    request=authority.PrivateHTTP.request
    def issue(self):
        parent=self.auth.AUTHORITY
        writer=parent.authenticate(parent.grant('writer')['credential'])
        return parent.delegate(writer,'private-child')
    def test_parent_http_rejects_delegation_only_bearer_with_omitted_or_parent_epoch(self):
        issued=self.issue()
        self.assertEqual(self.request(issued['credential'],'/health')[0],403)
        connection=http.client.HTTPConnection('127.0.0.1',self.http.server_port,timeout=2)
        try:
            connection.request('GET','/health',headers={'Authorization':'Bearer '+issued['credential']})
            response=connection.getresponse();response.read();self.assertEqual(response.status,403)
        finally:connection.close()
    def test_trusted_child_import_is_bound_to_exact_slot_and_child_host(self):
        self.assertIn('child_scope',inspect.signature(self.auth.Authority).parameters)
        issued=self.issue();parent=self.auth.AUTHORITY
        child=self.auth.Authority('child-admin',child_scope='private-child')
        child.import_delegation(issued,lambda:True);self.auth.AUTHORITY=child
        self.assertEqual(self.request(issued['credential'],'/health')[0],200)
        for epoch in (parent.host_epoch,'wrong-child-host',None):
            connection=http.client.HTTPConnection('127.0.0.1',self.http.server_port,timeout=2)
            try:
                headers={'Authorization':'Bearer '+issued['credential']}
                if epoch is not None:headers['X-Blender-AI-Host-Epoch']=epoch
                connection.request('GET','/health',headers=headers)
                response=connection.getresponse();response.read();self.assertEqual(response.status,403)
            finally:connection.close()
        wrong=self.auth.Authority('other-admin',child_scope='another-slot')
        with self.assertRaisesRegex(ValueError,'DELEGATION'):wrong.import_delegation(issued,lambda:True)

class TrustedResults(unittest.TestCase):
    setUpHTTP=dispatch.Dispatch.setUpHTTP
    setUp=dispatch.Dispatch.setUp
    close=dispatch.Dispatch.close
    principal=dispatch.Dispatch.principal
    call=dispatch.Dispatch.call
    def test_plain_false_partial_mutation_keeps_lease_rebased_to_observed_state(self):
        principal=self.principal('admin');target=self.revisions.observe()
        self.leases.MANAGER.acquire(principal,target,target['revision'],60,'failed');context=self.leases.MANAGER.private_delivery(principal,'failed')
        def partial(**arguments):self.scene.value='partial-mutation';return {'success':False,'errors':['expected fixture failure']}
        self.namespace['TOOLS']['create_scene']['fn']=partial
        result=self.call(principal,'create_scene',{},context)
        self.assertTrue(result['isError']);self.assertEqual(self.leases.MANAGER.status()['state'],'active')
        renewed=self.leases.MANAGER.private_after_write(principal,context)
        self.assertNotEqual(renewed['expected_revision'],context['expected_revision'])
        self.assertEqual(renewed['expected_revision'],self.leases.MANAGER.status()['revision'])
    def test_true_and_nested_failed_job_status_keep_normal_success_meaning(self):
        for body in ({'success':True},{'job':{'state':'failed','success':False}}):
            principal=self.principal('admin');target=self.revisions.observe()
            nonce=str(len(self.leases.MANAGER._receipts))
            self.leases.MANAGER.acquire(principal,target,target['revision'],60,nonce);context=self.leases.MANAGER.private_delivery(principal,nonce)
            self.namespace['TOOLS']['create_scene']['fn']=lambda **kwargs:body
            self.assertFalse(self.call(principal,'create_scene',{},context)['isError'])
            self.assertEqual(self.leases.MANAGER.status()['state'],'active')
            self.leases.MANAGER.release(principal,context)

class ProducerRevocation(unittest.TestCase):
    setUp=legacy.OwnershipTests.setUp
    record=legacy.OwnershipTests.record
    def attach(self, record, process):
        identifier=record['job_id']
        process._bridge_legacy_writer={'job_id':identifier,'root':str(self.jobs.JOB_ROOT.resolve()),
            'writer_host_epoch':record['writer_host_epoch'],'creator':record['creator'],'compat_identity':record['compat_identity']}
        self.jobs.ACTIVE[identifier]=process
    def test_revoked_queued_producer_never_opens_log_or_spawns_and_fifo_continues(self):
        record=self.record(status='queued',log_path=str(self.jobs.JOB_ROOT/'revoked.log'),command=['never-run'])
        original=self.fixture_principal
        valid=self.fixture_auth.AUTHORITY.authenticate(self.fixture_auth.AUTHORITY.grant('writer')['credential'])
        with self.fixture_auth.scope(valid):
            next_record=self.record(job_id='b'*16,status='queued',command=['valid-CPU-fixture'],
                creator=self.jobs.client_context.snapshot(),log_path=str(self.jobs.JOB_ROOT/'next.log'))
        self.fixture_auth.AUTHORITY.revoke(original['principal_id'])
        process=Mock(pid=1234)
        with patch.dict(self.jobs.worker_admission.GUARDS,{},clear=True),patch.object(self.jobs.subprocess,'Popen',return_value=process) as launch, \
             patch.object(self.jobs,'_queued_records',return_value=[record,next_record]),patch.object(self.jobs,'_running_job',return_value=None), \
             patch.object(self.jobs,'_schedule_queue_timer'):
            self.jobs._start_next_queued()
        self.assertEqual(launch.call_count,1);self.assertEqual(launch.call_args.args[0],next_record['command'])
        self.assertEqual(record['status'],'cancelled');self.assertFalse((self.jobs.JOB_ROOT/'revoked.log').exists())
        self.assertEqual(next_record['status'],'running')
    def test_revoke_does_not_block_retained_exit_or_timeout_maintenance(self):
        retained=[]
        for index,exited in enumerate((False,True)):
            events=[]
            class Process:
                returncode=0 if exited else None
                def poll(self):return self.returncode
                def terminate(self):self.events.append('terminate')
                def kill(self):self.events.append('kill')
                def wait(self,timeout):self.events.append('wait');self.returncode=0;return 0
            process=Process();process.events=events
            record=self.record(job_id=format(index,'016x'),status='running',deadline=1,timeout_seconds=1)
            self.attach(record,process);retained.append((record,events,exited))
        self.fixture_auth.AUTHORITY.revoke(self.fixture_principal['principal_id'])
        for record,events,exited in retained:
            result=self.jobs._refresh(record)
            self.assertEqual(result['status'],'completed' if exited else 'timeout')
            if not exited:self.assertIn('wait',events)
    def test_unproven_owned_stop_after_revoke_remains_blocking(self):
        import subprocess
        events=[]
        class Process:
            returncode=None
            def poll(self):return None
            def terminate(self):events.append('terminate')
            def kill(self):events.append('kill')
            def wait(self,timeout):events.append('wait');raise subprocess.TimeoutExpired('retained fixture',timeout)
        record=self.record(status='running',deadline=1,timeout_seconds=1);self.attach(record,Process())
        self.fixture_auth.AUTHORITY.revoke(self.fixture_principal['principal_id'])
        result=self.jobs._refresh(record)
        self.assertEqual(result['status'],'running');self.assertIsNotNone(self.jobs._admission_blocker())
        self.assertIn('terminate',events);self.assertIn('kill',events);self.assertIn('wait',events)

class PaintReader(unittest.TestCase):
    def test_missing_and_existing_paint_roots_are_read_without_creation(self):
        path=authority.ROOT/'tools/paint_projects.py';tree=ast.parse(path.read_text())
        nodes=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in {'list_paint_projects','_project_summary'}]
        with tempfile.TemporaryDirectory(dir=r'F:\Temp') as directory:
            root=Path(directory)/'paint';namespace={'PAINT_PROJECTS_ROOT':root,'MAX_PROJECTS':200,'PROJECT_FORMAT':1,'json':json,
                '_request':lambda:'request','_error':lambda *args:self.fail(str(args)),
                '_result':lambda value:value,'envelope':lambda request,status,data,content:data}
            exec(compile(ast.Module(body=nodes,type_ignores=[]),'actual_paint_list','exec'),namespace)
            self.assertEqual(namespace['list_paint_projects']()['count'],0);self.assertFalse(root.exists())
            root.mkdir();file=root/'existing.json';file.write_text(json.dumps({'format':1,'project_name':'existing','layers':[]}))
            before={p.name:p.read_bytes() for p in root.iterdir()};result=namespace['list_paint_projects']()
            self.assertEqual(result['count'],1);self.assertEqual(before,{p.name:p.read_bytes() for p in root.iterdir()})

if __name__=='__main__':unittest.main()
