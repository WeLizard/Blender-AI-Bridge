# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit serial native gates: S3 -> recovery -> conformance. No discovery or auto-run.

--blender, --temp-root, --output-root and frozen ZIP/version/SHA are explicit.
--selfcheck uses only fake stages and caller-owned temporary files, never Blender.
An interrupted/pending stage is NOT terminated: its nested cleanup stays unknown
until its own final report and retained stage Popen exit prove otherwise.
"""
from __future__ import annotations
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
import zipfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

_TESTS=Path(__file__).resolve().parent
sys.path.insert(0,str(_TESTS))
import shared_gpu_mcp_e2e as common
import contract_conformance_native as conformance

ROOT=_TESTS.parent
STAGES=('s3','recovery','conformance')
S3_SCENARIOS={
 'principals-roles-leases-and-deferred','ordinary-own-writes-settle-stable',
 'external-revision-bone_edit','external-revision-unsampled','external-revision-shared_mesh','external-revision-shared_material',
 'scene-identity-shared-data-and-real-load','actual-undo-redo-epochs','queued-expiry-no-effects',
 'queued-manual-bone-change-refused-at-start','actual-render-inflight-renew','actual-render-inflight-expiry',
 'actual-render-inflight-release','actual-render-inflight-revoke','actual-GUI-fast-viewport-state',
 'actual-late-Blender-timer-conflict','private-S2-scoped-delegation-and-parent-unreachable'}
D_SCENARIOS={
 'actual-MCP-authority-and-seven-existing-only-preview-denials',
 'finished-actual-CPU-task-while-original-worker-alive-only-task-recovery',
 'actual-original-owner-exit-same-file-proof-stale-CAS-overlay-and-replay',
 'actual-delegated-scope-denial-and-unsupported-old-legacy-chain'}
S3_PROXIES={name+'-stdio' for name in ('writer','rival','reader','volatile','delegator','admin','child-0','child-1')}
D_PROXIES={name+'-stdio' for name in ('recovery-admin','recovery-writer','recovery-reader')}
KINDS={'candidate','slot','slot_job','legacy_render','gpu_task','gpu_owner','gpu_prior'}


def atomic(path,value):
    temporary=path.with_suffix('.writing');temporary.write_text(json.dumps(value,indent=2),encoding='utf-8');temporary.replace(path)


def verify_frozen(args):
    assert args.zip.is_absolute() and args.zip.is_file()
    digest=hashlib.sha256(args.zip.read_bytes()).hexdigest();assert digest==args.expected_zip_sha256.lower(),'Frozen ZIP changed'
    with zipfile.ZipFile(args.zip) as archive:
        version=tomllib.loads(archive.read('blender_manifest.toml').decode('utf-8'))['version']
    assert version==args.expected_version,'Frozen ZIP version changed'
    return digest


def read_json_owned(path,parent):
    assert path.parent==parent and parent==parent.resolve(strict=True)
    assert not parent.is_symlink() and not getattr(parent,'is_junction',lambda:False)()
    assert not path.is_symlink() and path.resolve().parent==parent
    data=json.loads(path.read_text(encoding='utf-8'));assert isinstance(data,dict)
    return data


def positive_pid(value):return type(value) is int and value>0


def exact_scenarios(data,expected):
    rows=data.get('scenarios');assert isinstance(rows,list) and len(rows)==len(expected)
    assert {row.get('name') for row in rows}==expected and all(row.get('status')=='passed' for row in rows)
    return {row['name']:row['evidence'] for row in rows}


def exact_cleanup(data,proxies):
    rows=data.get('cleanup');assert isinstance(rows,list) and len(rows)==len(proxies)+1
    hosts=[row for row in rows if 'host_pid' in row];clients=[row for row in rows if 'proxy' in row]
    assert len(hosts)==1 and len(clients)==len(proxies) and {row['proxy'] for row in clients}==proxies
    assert hosts[0]['host_pid']==data['host_pid'] and hosts[0].get('confirmed_exit') is True
    pids=[hosts[0]['host_pid']]
    for row in clients:
        assert row.get('confirmed_exit') is True and row.get('reader_stopped') is True and positive_pid(row.get('pid'))
        assert type(row.get('exit_code')) is int;pids.append(row['pid'])
    assert all(positive_pid(pid) for pid in pids) and len(set(pids))==len(pids)
    stopped=data.get('host_stopped');assert isinstance(stopped,dict) and stopped.get('pid')==data['host_pid']
    assert stopped.get('cleanup_errors')==[] and type(hosts[0].get('exit_code')) is int
    return stopped


def common_report(data,stage,artifact,args,runner_pid):
    assert data.get('status')=='passed' and data.get('native_run') is True
    assert data.get('version')==args.expected_version and data.get('zip_sha256')==args.expected_zip_sha256.lower()
    assert data.get('runner_pid')==runner_pid and positive_pid(runner_pid)
    assert data.get('run_id')==artifact.name and data.get('artifact_root')==str(artifact)
    assert data.get('temp_root')==str(args.temp_root)
    assert data.get('package')==str(artifact/'package/blender_ai_bridge')
    assert data.get('package_unchanged') is True and data.get('cleanup_errors')==[]
    assert positive_pid(data.get('host_pid'))
    prefix={'s3':'s3-native-','recovery':'recovery-native-','conformance':'s3-conformance-'}[stage]
    run=args.temp_root/(prefix+artifact.name)
    assert data.get('base' if stage=='conformance' else 'work_root')==str(run)
    common.validate_native_run(run,args.temp_root,prefix)
    # runtime_qualified intentionally remains a human decision, not a stage flag.
    return run


def validate_stage(stage,data,artifact,args,runner_pid,durable=None):
    run=common_report(data,stage,artifact,args,runner_pid)
    if stage=='s3':
        cases=exact_scenarios(data,S3_SCENARIOS);stopped=exact_cleanup(data,S3_PROXIES)
        assert data.get('all_lifetimes_exit_proven') is True and data.get('monitor_stopped') is True and not data.get('monitor_error')
        assert data.get('futures_finished') is True and stopped.get('children_exited') is True and stopped.get('fixture_thread_stopped') is True
        children=stopped.get('children');assert isinstance(children,list) and len(children)==3
        assert all(positive_pid(row.get('pid')) and type(row.get('exit_code')) is int for row in children)
        queue=data.get('queue_fixture');assert isinstance(queue,dict) and queue.get('thread_stopped') is True and queue.get('posts')==[]
        png=data.get('gui_fast_png_evidence');assert isinstance(png,list) and len(png)==2 and {row.get('view') for row in png}=={'camera','current'}
        for row in png:
            assert row.get('requested_dimensions')==[256,256] and row.get('image_count')==1 and len(row.get('images',[]))==1
            image=row['images'][0];assert image.get('decode_valid') is True and image.get('signature_valid') is True and image.get('ihdr_valid') is True
            assert image.get('dimensions')==[256,256] and image.get('sha256')==image.get('file_sha256') and len(image.get('sha256',''))==64
        assert cases['actual-GUI-fast-viewport-state'].get('viewport_state_restored') is True
        private=cases['private-S2-scoped-delegation-and-parent-unreachable']
        assert private.get('independent_master_lease') is True and private.get('explicit_child_proxy') is True
        assert private.get('same_family_queued',{}).get('local_state')=='queued'
        for field in ('cancelled_before_first_finish','cancelled_after_first_finish'):
            record=private.get(field,{});assert record.get('local_state')=='cancelled' and record.get('job_id')==private['same_family_queued']['job_id']
            assert record.get('started_at') is None and record.get('progress') is None and record.get('result') is None and record.get('render_directory_exists') is False
        assert private.get('own_cancel')=='cancelled' and private.get('parent_unreachable_denied') is True and private.get('separate_child_scope_revocation_denied') is True
        assert len(private.get('verified_images',[]))==16 and private.get('publication',{}).get('sha256')
        samples=data.get('ledger_samples');assert isinstance(samples,list) and samples and any(row.get('records') for row in samples)
        assert all(sum(record['state'] in {'offered','running','cancel_requested','ownership_unknown'} for record in row['records'])<=1 for row in samples)
        return {'scenario_count':17,'coverage':'full S3 native gate','owned_cleanup':'proven'}
    if stage=='recovery':
        cases=exact_scenarios(data,D_SCENARIOS);stopped=exact_cleanup(data,D_PROXIES)
        assert stopped.get('all_owned_exited') is True and stopped.get('all_readers_stopped') is True
        workers=stopped.get('cpu_workers');assert isinstance(workers,list) and len(workers)==2 and {row.get('name') for row in workers}=={'terminal','orphan'}
        for row in workers:
            assert row.get('confirmed_exit') is True and row.get('stdout_eof_joined') is True and row.get('stderr_eof_joined') is True and positive_pid(row.get('pid'))
        processes=stopped.get('processes');assert isinstance(processes,list) and len(processes)==3
        assert all(positive_pid(row.get('pid')) and type(row.get('exit_code')) is int for row in processes)
        assert {row['pid'] for row in workers}.issubset({row['pid'] for row in processes})
        queue=data.get('queue_fixture');assert isinstance(queue,dict) and queue.get('thread_stopped') is True and queue.get('post_attempts')==[]
        assert data.get('coverage',{}).get('positive_native_kinds')==['gpu_task','gpu_owner']
        assert set(data['coverage'].get('missing_record_preview_denials',[]))==KINDS
        for kind,name in (('gpu_task','finished-actual-CPU-task-while-original-worker-alive-only-task-recovery'),('gpu_owner','actual-original-owner-exit-same-file-proof-stale-CAS-overlay-and-replay')):
            evidence=cases[name];assert evidence.get('kind')==kind and evidence.get('state')=='resolved_retained'
            assert evidence.get('durable_receipt',{}).get('sha256') and isinstance(evidence.get('replay'),dict)
        return {'scenario_count':4,'coverage':'native positive gpu_task/gpu_owner; other positive chains CPU only, not all-seven native','owned_cleanup':'proven'}
    assert stage=='conformance' and durable is not None
    conformance.require_complete_report(data.get('client_exit_code'),durable)
    assert data.get('durable_report_available') is True
    rows=data.get('cleanup');assert isinstance(rows,list) and len(rows)==2
    hosts=[row for row in rows if row.get('host') is True];clients=[row for row in rows if row.get('client') is True]
    assert len(hosts)==len(clients)==1 and hosts[0].get('pid')==data['host_pid'] and clients[0].get('pid')==data.get('client_pid')
    assert all(row.get('confirmed_exit') is True and type(row.get('exit_code')) is int for row in rows)
    assert data.get('client_exit_code')==0 and clients[0].get('exit_code')==0
    stopped=data.get('host_stopped');assert isinstance(stopped,dict) and stopped.get('pid')==data['host_pid'] and stopped.get('cleanup_errors')==[]
    assert stopped.get('server_stopped') is True and stopped.get('slots_manager_stopped') is True and stopped.get('fixture_pass_stopped') is True
    first=data.get('fixture_pass_first');last=data.get('fixture_pass_last');identity=data.get('fixture_pass_identity')
    assert isinstance(identity,dict) and identity.get('pid')==data['host_pid'] and identity.get('instance_id')==data.get('ready',{}).get('instance_id')
    assert all(first.get(key)==last.get(key)==identity.get(key) for key in ('host_epoch','instance_id','pid'))
    assert first.get('stopped') is False and last.get('stopped') is True and type(first.get('counter')) is int and first['counter']>0 and type(last.get('counter')) is int and last['counter']>=first['counter']
    assert stopped.get('fixture_pass_last')==last
    assert str(data.get('captured_output_secret_scan','')).startswith('passed: stdout/logs AND durable report bytes, known admin credential + private transport keys;')
    return {'schema_count':12,'live_contract_tool_count':7,'check_count':16,'coverage':'12 schemas; exact 7 live contract tools, not all 12 live','owned_cleanup':'proven'}


class Pipeline:
    def __init__(self,args,artifact):
        self.args=args;self.artifact=artifact;self.report_path=artifact/'native.report.json'
        self.report={'status':'running','native_run':True,'runner_pid':os.getpid(),'zip':str(args.zip),
                     'version':args.expected_version,'zip_sha256':args.expected_zip_sha256.lower(),
                     'temp_root':str(args.temp_root),'artifact_root':str(artifact),'stages':[],
                     'qualification':'actual stage evidence only; human/runtime qualification separate',
                     'interruption_policy':'no nested PID control or stage terminate; wait for real cleanup, otherwise pending/unknown'}
    def save(self):atomic(self.report_path,self.report)
    def wait_interrupted(self,process,row):
        deadline=time.monotonic()+self.args.cleanup_grace_seconds
        while True:
            remaining=deadline-time.monotonic()
            if remaining<=0:return process.poll() is not None
            try:process.wait(timeout=remaining);return True
            except subprocess.TimeoutExpired:return False
            except (KeyboardInterrupt,SystemExit):
                row['interrupt_count']=row.get('interrupt_count',1)+1
                try:self.save()
                except BaseException:pass
    def run(self):
        stages_parent=self.artifact/'stages';stages_parent.mkdir(exist_ok=False)
        self.save()
        for number,stage in enumerate(STAGES,1):
            verify_frozen(self.args)  # Before EVERY original stage Popen.
            directory=stages_parent/('%02d-'%number+stage+'-'+uuid.uuid4().hex[:10]);assert not directory.exists()
            script={'s3':'s3_mcp_e2e.py','recovery':'recovery_mcp_e2e.py','conformance':'contract_conformance_native.py'}[stage]
            allow={'s3':'--allow-native-gpu-window','recovery':'--allow-native-recovery-window','conformance':'--allow-owned-conformance-window'}[stage]
            command=[self.args.python,str(_TESTS/script),'--zip',str(self.args.zip),'--expected-version',self.args.expected_version,
                     '--expected-zip-sha256',self.args.expected_zip_sha256.lower(),'--blender',str(self.args.blender),
                     '--temp-root',str(self.args.temp_root),'--output-root',str(directory),allow]
            row={'name':stage,'status':'starting','artifact_root':str(directory),'command':command};self.report['stages'].append(row);self.save()
            environment={key:value for key,value in os.environ.items() if not key.startswith('BLENDER_AI_BRIDGE_')}
            environment.update(TEMP=str(self.args.temp_root),TMP=str(self.args.temp_root),TMPDIR=str(self.args.temp_root),PYTHONDONTWRITEBYTECODE='1',PYTHONUTF8='1',PYTHONIOENCODING='utf-8',BLENDER_BRIDGE_COMFY_URL='http://127.0.0.1:1')
            process=None;interrupted=False
            with (self.artifact/(stage+'.stage.log')).open('w',encoding='utf-8') as logfile:
                try:
                    process=subprocess.Popen(command,cwd=ROOT,env=environment,stdout=logfile,stderr=subprocess.STDOUT)
                    row.update(status='running',runner_pid=process.pid);self.save()
                    try:process.wait()
                    except (KeyboardInterrupt,SystemExit):
                        interrupted=True;row.update(status='stopping',interrupt_count=1,nested_cleanup='unknown')
                        self.report['status']='interrupted'
                        try:self.save()
                        except BaseException:pass
                        if not self.wait_interrupted(process,row):
                            row.update(status='pending',pending_stage_pid=process.pid,nested_cleanup='unknown')
                            self.report['status']='pending';self.save();return 1
                    row['exit_code']=process.returncode
                    report_name='launcher.report.json' if stage=='conformance' else 'report.json'
                    data=read_json_owned(directory/report_name,directory)
                    durable=read_json_owned(directory/'conformance.report.json',directory) if stage=='conformance' else None
                    assert process.returncode==0,'Stage exited nonzero; no later stage may start'
                    row['evidence']=validate_stage(stage,data,directory,self.args,process.pid,durable)
                    row.update(status='passed',nested_cleanup='proven',report_sha256=hashlib.sha256((directory/report_name).read_bytes()).hexdigest())
                    self.save()
                    if interrupted:self.report['status']='interrupted';self.save();return 1
                except BaseException as exc:
                    row.update(status='failed',error_type=type(exc).__name__)
                    if process is not None and process.poll() is None:row.update(status='pending',pending_stage_pid=process.pid,nested_cleanup='unknown')
                    else:row.setdefault('nested_cleanup','unknown')
                    self.report['status']='failed' if row['status']!='pending' else 'pending'
                    try:self.save()
                    except BaseException:pass
                    return 1
        self.report['status']='passed';self.save();return 0


def cpu_s3_report(artifact,args,pid):
    """Synthetic parser fixture only; never evidence of product execution."""
    host=pid+1;run=args.temp_root/('s3-native-'+artifact.name);run.mkdir()
    cases=[{'name':name,'status':'passed','evidence':{}} for name in sorted(S3_SCENARIOS)]
    by_name={row['name']:row['evidence'] for row in cases}
    by_name['actual-GUI-fast-viewport-state']['viewport_state_restored']=True
    queued={'job_id':'cpu-second','local_state':'queued','started_at':None,'progress':None,'result':None,'render_directory_exists':False}
    cancelled={**queued,'local_state':'cancelled'}
    by_name['private-S2-scoped-delegation-and-parent-unreachable'].update(
        independent_master_lease=True,explicit_child_proxy=True,same_family_queued=queued,
        cancelled_before_first_finish=cancelled,cancelled_after_first_finish=cancelled,
        own_cancel='cancelled',parent_unreachable_denied=True,separate_child_scope_revocation_denied=True,
        verified_images=[{} for _ in range(16)],publication={'sha256':'c'*64})
    return {'status':'passed','native_run':True,'runtime_qualified':False,'runner_pid':pid,'run_id':artifact.name,
            'artifact_root':str(artifact),'temp_root':str(args.temp_root),'work_root':str(run),
            'package':str(artifact/'package/blender_ai_bridge'),'version':args.expected_version,'zip_sha256':args.expected_zip_sha256,
            'package_unchanged':True,'cleanup_errors':[],'host_pid':host,'scenarios':cases,
            'cleanup':[{'proxy':name,'pid':pid+10+index,'exit_code':0,'confirmed_exit':True,'reader_stopped':True} for index,name in enumerate(sorted(S3_PROXIES))]+[{'host_pid':host,'exit_code':0,'confirmed_exit':True}],
            'host_stopped':{'pid':host,'cleanup_errors':[],'children_exited':True,'fixture_thread_stopped':True,
                            'children':[{'pid':pid+100+index,'exit_code':0} for index in range(3)]},
            'all_lifetimes_exit_proven':True,'monitor_stopped':True,'futures_finished':True,
            'queue_fixture':{'thread_stopped':True,'posts':[]},
            'gui_fast_png_evidence':[{'view':view,'requested_dimensions':[256,256],'image_count':1,
                                     'images':[{'decode_valid':True,'signature_valid':True,'ihdr_valid':True,'dimensions':[256,256],'sha256':'d'*64,'file_sha256':'d'*64}]} for view in ('camera','current')],
            'ledger_samples':[{'records':[{'state':'running'}]}]}


def selfcheck(temp_root):
    common.native_parent_identity(temp_root)
    with tempfile.TemporaryDirectory(prefix='native-sequence-cpu-',dir=temp_root) as temporary:
        base=Path(temporary).resolve();assert base.parent==temp_root
        alternate=base/'portable-parent-not-a-hardcoded-drive';alternate.mkdir()
        identity=common.native_parent_identity(alternate)
        own=alternate/'s3-native-cpu-anchor';own.mkdir();assert common.validate_native_run(own,alternate,'s3-native-',identity)==identity
        for parent_id,prefix in (([identity[0],identity[1]+1],'s3-native-'),(identity,'recovery-native-')):
            try:common.validate_native_run(own,alternate,prefix,parent_id)
            except AssertionError:pass
            else:raise AssertionError('Actual private anchor validator accepted wrong identity/prefix')
        archive=base/'cpu-frozen.zip'
        with zipfile.ZipFile(archive,'w') as target:target.writestr('blender_manifest.toml','version = "0.0.cpu"')
        args=SimpleNamespace(zip=archive,expected_version='0.0.cpu',expected_zip_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
                             temp_root=alternate,blender=base/'never-started-blender.exe',python=sys.executable,cleanup_grace_seconds=0.01)
        verify_frozen(args)
        artifact=base/'cpu-s3-stage';artifact.mkdir();valid=cpu_s3_report(artifact,args,90001)
        assert validate_stage('s3',valid,artifact,args,90001)['scenario_count']==17
        mutations=[]
        value=copy.deepcopy(valid);value['scenarios'].pop();mutations.append(value)
        value=copy.deepcopy(valid);value['cleanup'][0]['reader_stopped']=False;mutations.append(value)
        value=copy.deepcopy(valid);value['package_unchanged']=False;mutations.append(value)
        value=copy.deepcopy(valid);value['runner_pid']=90003;mutations.append(value)
        value=copy.deepcopy(valid);value['run_id']='old-report';mutations.append(value)
        value=copy.deepcopy(valid);value['zip_sha256']='0'*64;mutations.append(value)
        value=copy.deepcopy(valid);value['native_run']=False;mutations.append(value)
        value=copy.deepcopy(valid);value['status']='prepared';mutations.append(value)
        value=copy.deepcopy(valid);value['gui_fast_png_evidence'][0]['images'][0]['dimensions']=[1920,1080];mutations.append(value)
        for value in mutations:
            try:validate_stage('s3',value,artifact,args,90001)
            except AssertionError:pass
            else:raise AssertionError('Strict stage validator accepted incomplete/wrong-run/unclean report')
        try:read_json_owned(artifact/'missing.report.json',artifact)
        except FileNotFoundError:pass
        else:raise AssertionError('Missing durable stage report accepted')
        # Causal sequencing: failure or missing final report after a fake stage exit
        # prevents the recovery and conformance Popen calls entirely.
        for returncode in (1,0):
            output=base/('cpu-pipeline-exit-'+str(returncode));output.mkdir()
            fake=Mock(pid=91001,returncode=returncode);fake.wait.return_value=returncode;fake.poll.return_value=returncode
            with patch.object(subprocess,'Popen',return_value=fake) as popen:
                pipeline=Pipeline(args,output);assert pipeline.run()==1
                assert popen.call_count==1 and len(pipeline.report['stages'])==1
            fake.terminate.assert_not_called();fake.kill.assert_not_called()
        output=base/'cpu-pipeline-interrupt';output.mkdir()
        fake=Mock(pid=92001,returncode=None);fake.poll.return_value=None
        fake.wait.side_effect=[KeyboardInterrupt(),KeyboardInterrupt(),subprocess.TimeoutExpired('CPU fake stage',0.01)]
        with patch.object(subprocess,'Popen',return_value=fake) as popen:
            pipeline=Pipeline(args,output);assert pipeline.run()==1 and popen.call_count==1
            assert pipeline.report['status']=='pending' and pipeline.report['stages'][0]['nested_cleanup']=='unknown'
            assert pipeline.report['stages'][0]['pending_stage_pid']==fake.pid and pipeline.report['stages'][0]['interrupt_count']==2
        fake.terminate.assert_not_called();fake.kill.assert_not_called()
        # Actual scenario wrappers propagate interruption into their outer finally.
        import s3_mcp_e2e as s3
        import recovery_mcp_e2e as recovery
        for run_type in (s3.Run,recovery.Run):
            run=object.__new__(run_type);run.report={'scenarios':[]};run.audit=Mock();run.drivers={}
            try:run.scenario('CPU interruption',lambda:(_ for _ in ()).throw(KeyboardInterrupt()))
            except KeyboardInterrupt:pass
            else:raise AssertionError('Actual scenario wrapper swallowed interruption')
            assert run.report['scenarios'][0]['status']=='failed'
    print('NATIVE_SEQUENCE_CPU_SELFCHECK_PASS: strict report/cleanup/frozen identity, missing/subset/unclean rejection, S3 fail stops D, interrupt pending+no PID killing; no processes/native/GPU')
    return 0


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--selfcheck',action='store_true');parser.add_argument('--temp-root',type=Path)
    parser.add_argument('--output-root',type=Path);parser.add_argument('--blender',type=Path);parser.add_argument('--python',default=sys.executable)
    parser.add_argument('--zip',type=Path);parser.add_argument('--expected-version');parser.add_argument('--expected-zip-sha256')
    parser.add_argument('--allow-native-window',action='store_true')
    parser.add_argument('--cleanup-grace-seconds',type=float,default=180)
    args=parser.parse_args()
    if args.temp_root is None or not args.temp_root.is_absolute():parser.error('--temp-root is an explicit existing absolute caller-owned directory')
    common.native_parent_identity(args.temp_root)
    if args.selfcheck:return selfcheck(args.temp_root)
    if not (args.allow_native_window and args.zip and args.expected_version and args.expected_zip_sha256 and args.blender and args.output_root):
        parser.error('Explicit root grant, frozen ZIP/version/SHA, --blender and fresh --output-root are required before any stage launch')
    if not args.output_root.is_absolute() or not args.blender.is_absolute():parser.error('--output-root and --blender must be absolute')
    if not 1<=args.cleanup_grace_seconds<=600:parser.error('--cleanup-grace-seconds must be 1..600')
    args.zip=args.zip.resolve(strict=True);assert args.blender.is_file()
    verify_frozen(args)
    artifact=common.create_native_output(args.output_root)
    pipeline=Pipeline(args,artifact)
    try:result=pipeline.run()
    except BaseException as exc:
        pipeline.report.update(status='failed',error_type=type(exc).__name__)
        try:pipeline.save()
        except BaseException:pass
        result=1
    print(json.dumps({'report':str(pipeline.report_path),'status':pipeline.report['status']}))
    return result


if __name__=='__main__':raise SystemExit(main())
