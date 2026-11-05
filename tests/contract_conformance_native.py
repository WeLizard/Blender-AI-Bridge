# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicitly gated isolated conformance launcher. --selfcheck is external Python only.

No --prepare-only/native auto-start. A later separate root serial GPU grant is
required before --allow-owned-conformance-window. Exact ZIP extraction is private.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid
import types
from unittest.mock import Mock, patch

HERE=Path(__file__).resolve().parent
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
import shared_gpu_mcp_e2e as common

PROFILES={'BLENDER_USER_CONFIG':'config','BLENDER_USER_SCRIPTS':'scripts',
          'BLENDER_USER_DATAFILES':'datafiles','BLENDER_USER_EXTENSIONS':'extensions',
          'APPDATA':'appdata','LOCALAPPDATA':'localappdata','USERPROFILE':'userprofile'}
GUI_FLAGS=['--factory-startup','--disable-autoexec','--python-exit-code','1']
RESULT_NAME='conformance.report.json'
LIVE_NAMES={'get_capabilities','observe_scene','crop_observation','pick_surface','inspect_object','compare_observations','analyze_reference'}
CHECK_NAMES={'setup','capabilities_fields','capabilities_session','observe_complete','observation_schema','registry_pointers','image_delivery',
             'code_missing_session_id','code_unknown_session','code_crop_out_of_bounds','code_pick_out_of_bounds','code_object_not_found',
             'code_incomparable','code_artifact_unavailable','code_model_unavailable','code_stale_observation'}
UNCONFIGURED=('BLENDER_AI_BRIDGE_SHARED_GPU_ROOT','BLENDER_AI_BRIDGE_SLOT_ROOT',
              'BLENDER_AI_BRIDGE_CANDIDATE_ROOT','BLENDER_AI_BRIDGE_CREDENTIAL_FILE')


def atomic(path,value):
    temporary=path.with_suffix('.writing')
    temporary.write_text(json.dumps(value,indent=2),encoding='utf-8');temporary.replace(path)


def fresh_profile(base,temp_root):
    common.validate_native_run(base,temp_root,'s3-conformance-')
    assert base.is_dir() and not any(base.iterdir()),'Profile root must be freshly owned and empty'
    env={key:value for key,value in os.environ.items()
         if not key.startswith('BLENDER_AI_BRIDGE_') and not key.startswith('BLENDER_SYSTEM_')
         and key not in {'PYTHONPATH','PYTHONUSERBASE'}}
    for key,relative in PROFILES.items():
        path=base/relative;path.mkdir(exist_ok=False);env[key]=str(path)
    temporary=base/'tmp';temporary.mkdir(exist_ok=False)
    env.update(TEMP=str(temporary),TMP=str(temporary),TMPDIR=str(temporary),PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1')
    discovery=base/'discovery';discovery.mkdir(exist_ok=False)
    operations=base/'operations';operations.mkdir(exist_ok=False)
    env['BLENDER_AI_BRIDGE_DISCOVERY_DIR']=str(discovery)
    env['BLENDER_AI_BRIDGE_OPERATIONS_LOG']=str(operations/'operations.jsonl')
    # Defense in depth before the conformance fixture's explicit Comfy stub.
    env['BLENDER_BRIDGE_COMFY_URL']='http://127.0.0.1:1'
    assert all(key not in env for key in UNCONFIGURED)
    assert not any((base/'config').iterdir())
    return env


class PassMarkerReader:
    """Stateful validation of a PUBLIC test barrier, never process/lifetime authority."""
    def __init__(self,path,expected):
        assert path.is_absolute() and path.name=='fixture-pass.json'
        self.path=path;self.parent=path.parent.resolve(strict=True)
        assert path.parent==self.parent and not path.parent.is_symlink()
        assert not getattr(path.parent,'is_junction',lambda:False)()
        stat=self.parent.stat();self.parent_identity=(stat.st_dev,stat.st_ino)
        assert set(expected)=={'host_epoch','instance_id','pid'}
        self.expected=dict(expected);self.last_counter=None
        self._check_parent()
    def _check_parent(self):
        assert not self.path.is_symlink(),'Fixture file symlink forbidden'
        assert not self.path.parent.is_symlink(),'Fixture parent symlink forbidden'
        assert not getattr(self.path.parent,'is_junction',lambda:False)(),'Fixture parent junction forbidden'
        assert self.path.parent.resolve(strict=True)==self.parent,'Fixture parent path redirected'
        stat=self.path.parent.stat()
        assert (stat.st_dev,stat.st_ino)==self.parent_identity,'Fixture parent identity changed'
    def read(self,*,allow_stopped=False):
        self._check_parent()
        marker=json.loads(self.path.read_text(encoding='utf-8'))
        self._check_parent()  # Also reject a parent redirect across the read.
        assert set(marker)=={'host_epoch','instance_id','pid','counter','stopped'}
        assert type(marker['counter']) is int and marker['counter']>=0
        assert type(marker['pid']) is int and marker['pid']>0 and type(marker['stopped']) is bool
        assert all(isinstance(marker[key],str) and marker[key] for key in ('host_epoch','instance_id'))
        assert all(marker[key]==self.expected[key] for key in ('host_epoch','instance_id','pid')),'Fixture host tuple changed'
        assert self.last_counter is None or marker['counter']>=self.last_counter,'Fixture counter rolled back'
        assert allow_stopped or not marker['stopped'],'Fixture callback loop stopped'
        self.last_counter=marker['counter']
        # Intentionally no FILE inode pin: each expected atomic replace changes it.
        return marker
    def advanced_after(self,baseline):
        assert type(baseline) is int and baseline>=0
        marker=self.read()
        return marker if marker['counter']>baseline else None


def verify_result_path(artifact,path):
    assert artifact.is_absolute() and path.is_absolute()
    assert not artifact.is_symlink() and not getattr(artifact,'is_junction',lambda:False)()
    assert path==artifact/RESULT_NAME and not path.is_symlink(),'Report path escaped exact owned artifact name'
    assert path.parent.resolve(strict=True)==artifact.resolve(strict=True)
    assert path.resolve().parent==artifact.resolve(strict=True),'Report path redirected outside own artifact root'
    return path


def read_durable_report(artifact,path):
    verify_result_path(artifact,path)
    raw=path.read_bytes()
    value=json.loads(raw.decode('utf-8'))
    assert isinstance(value,dict),'Durable report must be a JSON object'
    return value,raw


def check_public_output(raw,secret=None):
    assert not secret or secret.encode('utf-8') not in raw,'Known credential in captured output'
    assert not any(key in raw for key in (b'_bridge_private',b'lease_token',b'blender_ai_bridge/acquire_nonce')),'Private transport key in captured output'


def require_complete_report(exit_code,report):
    assert exit_code==0,'Nonzero client exit cannot be overridden by a report'
    assert report.get('report_complete') is True and report.get('ok') is True,'Report incomplete or failed'
    assert type(report.get('contract_tools')) is int and report['contract_tools']==12
    assert report.get('missing')==[] and report.get('invalid_schemas')==[]
    assert report.get('mismatch_count')==0 and not report.get('mismatches')
    assert type(report.get('live_contract_tool_count')) is int and report['live_contract_tool_count']==7
    names=report.get('live_contract_tool_names')
    assert isinstance(names,list) and len(names)==7 and set(names)==LIVE_NAMES
    checks=report.get('checks');assert isinstance(checks,dict) and set(checks)==CHECK_NAMES and all(value is True for value in checks.values())
    assert report.get('failures')==[] and not report.get('blocked_reason') and not report.get('blocked_checks') and not report.get('live_error')
    return True


def conformance_client_env(host_env):
    result=dict(host_env);result.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8');return result


def spawn_conformance_client(command,host_env,logfile):
    return subprocess.Popen(command,cwd=ROOT,env=conformance_client_env(host_env),stdout=logfile,stderr=subprocess.STDOUT)


def conformance_command(python,package,credential,marker,result_path):
    assert package.is_absolute() and credential.is_absolute() and marker.is_absolute()
    assert credential.parent==marker.parent and marker.name=='fixture-pass.json'
    verify_result_path(package.parent.parent,result_path)
    return [python,str(ROOT/'tests/contract_conformance.py'),'--addon-root',str(package.parent),
            '--credential-file',str(credential),'--fixture-pass-file',str(marker),'--report-file',str(result_path)]


def wait_owned(process,predicate,timeout,label):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        if predicate():return
        if process.poll() is not None:raise RuntimeError(label+': retained process exited before readiness')
        time.sleep(0.05)
    raise TimeoutError(label)


def stop_retained(process,grace):
    result={'pid':process.pid}
    try:process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        result['terminate_requested']=True;process.terminate()
        try:process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            result['kill_requested']=True;process.kill();process.wait(timeout=10)
    result.update(exit_code=process.returncode,confirmed_exit=process.poll() is not None)
    return result


class OwnedRun:
    def __init__(self,artifact,base,report):
        self.artifact=artifact;self.base=base;self.report=report;self.report_path=artifact/'launcher.report.json'
        self.host=None;self.client=None;self.hostlog=None;self.clientlog=None;self.package=None;self.pass_reader=None
        self.result_path=verify_result_path(artifact,artifact/RESULT_NAME)
        assert not self.result_path.exists(),'Fresh conformance report path already exists'
        self.report['conformance_report_path']=str(self.result_path)
    def save(self):atomic(self.report_path,self.report)
    def attempt(self,label,function):
        try:return function()
        except BaseException as exc:
            # Error type only: native errors may contain private credential data.
            self.report['cleanup_errors'].append({'resource':label,'error_type':type(exc).__name__})
            self.report['status']='failed';return None
    def cleanup(self):
        try:
            if self.client is not None:
                result=self.attempt('retained conformance Python',lambda:stop_retained(self.client,5))
                self.report['cleanup'].append({'client':True,**(result or {})})
            if self.host is not None:
                self.attempt('exact own host stop flag',lambda:(self.base/'stop').touch())
                result=self.attempt('retained GUI host',lambda:stop_retained(self.host,60))
                self.report['cleanup'].append({'host':True,**(result or {})})
        finally:
            try:
                if self.clientlog is not None:self.attempt('client logfile',self.clientlog.close)
                if self.hostlog is not None:self.attempt('host logfile',self.hostlog.close)
            finally:
                def verify():
                    if self.package is not None:
                        self.report['package_unchanged']=common.manifest(self.package)==self.report['package_before']
                        assert self.report['package_unchanged']
                    stopped=self.base/'stopped.json'
                    if stopped.exists():self.report['host_stopped']=json.loads(stopped.read_text(encoding='utf-8'))
                    marker_path=self.base/'fixture-pass.json'
                    if marker_path.exists() and self.pass_reader is not None:
                        self.report['fixture_pass_last']=self.pass_reader.read(allow_stopped=True)
                    elif marker_path.exists():
                        self.report['fixture_pass_validation_initialized']=False
                    credential=self.base/'admin.credential.json'
                    private=json.loads(credential.read_text(encoding='utf-8')) if credential.exists() else {}
                    secret=private.get('credential')
                    for filename in ('master.log','conformance.log',RESULT_NAME):
                        path=self.artifact/filename
                        if not path.exists():continue
                        if filename==RESULT_NAME:verify_result_path(self.artifact,path)
                        check_public_output(path.read_bytes(),secret)
                    self.report['captured_output_secret_scan']='passed: stdout/logs AND durable report bytes, known admin credential + private transport keys; internal lease token value not exposed to launcher'
                    if self.report['status']=='passed':
                        assert self.report.get('host_stopped',{}).get('server_stopped')
                        assert self.report['host_stopped'].get('slots_manager_stopped')
                        assert self.report['fixture_pass_last']['stopped'] and self.report['host_stopped'].get('fixture_pass_stopped')
                        assert self.report['fixture_pass_last']['counter']>=self.report['fixture_pass_first']['counter']
                        assert self.report['host_stopped'].get('fixture_pass_last')==self.report['fixture_pass_last']
                        assert not self.report['host_stopped'].get('cleanup_errors')
                        assert self.report['cleanup'] and all(row.get('confirmed_exit') for row in self.report['cleanup'])
                self.attempt('post-cleanup package/host/output verification',verify)
                # This is always attempted, including extraction/startup/client/cleanup failure.
                self.attempt('persist final launcher report',self.save)
                if any(row['resource']=='persist final launcher report' for row in self.report['cleanup_errors']):
                    print('CONFORMANCE_REPORT_PERSISTENCE_FAILED',file=sys.stderr)
    def launch(self,args):
        parent_identity=common.native_parent_identity(args.temp_root)
        self.base.mkdir(exist_ok=False);common.validate_native_run(self.base,args.temp_root,'s3-conformance-',parent_identity)
        env=fresh_profile(self.base,args.temp_root)
        self.report.update(profile={key:env[key] for key in (*PROFILES,'TEMP','TMP','TMPDIR')},unconfigured_env_absent=list(UNCONFIGURED),
                           output_strategy='retained files; no PIPE/drainer threads',real_comfy_endpoint_disabled=True)
        package,version,digest=common.prepare_package(args,self.artifact)
        self.package=package;self.report.update(version=version,zip_sha256=digest,package=str(package),package_before=common.manifest(package));self.save()
        if os.name!='nt':raise RuntimeError('No reviewed minimized/nonactivating GUI startup for this platform')
        startup=subprocess.STARTUPINFO();startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW;startup.wShowWindow=7
        command=[str(args.blender.resolve()),*GUI_FLAGS,'--python',str(HERE/'contract_conformance_host.py'),'--',str(self.base),str(package),str(args.temp_root),json.dumps(parent_identity)]
        self.hostlog=(self.artifact/'master.log').open('w',encoding='utf-8')
        self.host=subprocess.Popen(command,cwd=self.base,env=env,stdout=self.hostlog,stderr=subprocess.STDOUT,
                                   startupinfo=startup,creationflags=0x00000008)
        self.report.update(host_command=command,host_pid=self.host.pid,gui_show_command='SW_SHOWMINNOACTIVE');self.save()
        wait_owned(self.host,lambda:(self.base/'ready.json').exists(),90,'isolated conformance host ready')
        ready=json.loads((self.base/'ready.json').read_text(encoding='utf-8'))
        assert ready['shared_gpu_configured'] is False and ready['slot_manager'] is False
        assert ready['product_timer_registered'] and ready['request_timeout']>=600 and ready['principal']['role']=='admin'
        self.report['ready']=ready
        credential=self.base/'admin.credential.json';assert credential.is_file()
        private=json.loads(credential.read_text(encoding='utf-8'))
        assert private['instance_id']==ready['instance_id'],'Credential/READY instance mismatch'
        identity={'host_epoch':private['host_epoch'],'instance_id':ready['instance_id'],'pid':self.host.pid}
        assert ready['fixture_pass_identity']==identity,'READY/credential/retained-Popen tuple mismatch'
        marker=self.base/'fixture-pass.json';assert marker.is_absolute() and marker.parent.resolve()==self.base.resolve()
        assert ready['fixture_pass_file']==str(marker)
        self.pass_reader=PassMarkerReader(marker,identity)
        initial=self.pass_reader.read()
        self.report['fixture_pass_identity']=identity
        self.report['fixture_pass_parent_pin']={'path':str(self.pass_reader.parent),'stat_dev_ino':list(self.pass_reader.parent_identity)}
        wait_owned(self.host,lambda:self.pass_reader.advanced_after(initial['counter']) is not None,15,'strict actual GUI callback advance after READY observation')
        self.report['fixture_pass_first']=self.pass_reader.read()
        self.report['fixture_pass_semantics']='real main-thread callbacks; stateful parent pin/host tuple/nondecreasing reads and explicit strict wait; public TEST barrier, not lifetime/security proof'
        self.save()
        # The client loads the exact extracted package parent and only our private
        # explicit credential. It cannot auto-spawn or discover the owner's host.
        client=conformance_command(args.python,package,credential,marker,self.result_path)
        self.clientlog=(self.artifact/'conformance.log').open('w',encoding='utf-8')
        self.client=spawn_conformance_client(client,env,self.clientlog)
        self.report['client_io_environment']={'PYTHONUTF8':'1','PYTHONIOENCODING':'utf-8'}
        self.report.update(client_command=client,client_pid=self.client.pid);self.save()
        self.client.wait(timeout=900)
        self.report['client_exit_code']=self.client.returncode
        self.clientlog.flush()
        try:
            durable,report_bytes=read_durable_report(self.artifact,self.result_path)
            check_public_output(report_bytes,private.get('credential'))
            self.report['durable_report_available']=True
            # Preserve a safe first diagnosis even for nonzero or incomplete results.
            keys=('report_complete','ok','contract_tools','live_contract_tool_count','live_contract_tool_names',
                  'missing','invalid_schemas','mismatch_count','checks','negative_codes','failures','blocked_reason','live_error',
                  'primary_setup_response','lease_cleanup_error')
            self.report['durable_report_summary']={key:durable.get(key) for key in keys if key in durable}
            self.save()
        except BaseException as exc:
            self.report.update(durable_report_available=False,durable_report_error_type=type(exc).__name__)
            self.save();raise
        require_complete_report(self.client.returncode,durable)
        text=(self.artifact/'conformance.log').read_text(encoding='utf-8',errors='replace')
        self.report['stdout_success_marker_present']=text.rstrip().endswith('CONFORMANCE_OK')  # secondary diagnostic only
        self.report['status']='passed'


def selfcheck(temp_root):
    assert ROOT/'tests/contract_conformance.py'==ROOT/'tests'/'contract_conformance.py'
    assert (ROOT/'tests/contract_conformance.py').is_file() and (HERE/'contract_conformance_host.py').is_file()
    with tempfile.TemporaryDirectory(prefix='s3-conformance-selfcheck-',dir=temp_root) as temporary:
        base=Path(temporary).resolve()
        assert base.parent==temp_root and base.name.startswith('s3-conformance-')
        with patch.dict(os.environ,{key:'NEVER_READ_INHERITED_DATA' for key in (*UNCONFIGURED,'BLENDER_AI_BRIDGE_INSTANCE_ID','BLENDER_SYSTEM_SCRIPTS','PYTHONPATH')},clear=False):
            env=fresh_profile(base,temp_root)
        assert all(key not in env for key in UNCONFIGURED)
        assert 'BLENDER_AI_BRIDGE_INSTANCE_ID' not in env and 'BLENDER_SYSTEM_SCRIPTS' not in env and 'PYTHONPATH' not in env
        assert len({env[key] for key in PROFILES})==7 and all(Path(env[key]).is_dir() for key in PROFILES)
        assert env['TEMP']==env['TMP']==env['TMPDIR']==str(base/'tmp')
        assert not any((base/'config').iterdir())
        assert env['BLENDER_BRIDGE_COMFY_URL']=='http://127.0.0.1:1'
        # Load only helper definitions with minimal bpy/addon_utils stubs; main is never run.
        spec=importlib.util.spec_from_file_location('conformance_marker_cpu_host',HERE/'contract_conformance_host.py')
        helper=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{'bpy':types.ModuleType('bpy'),'addon_utils':types.ModuleType('addon_utils')}):
            spec.loader.exec_module(helper)
        identity={'host_epoch':'cpu-host-epoch','instance_id':'cpu-instance','pid':90002}
        parent=base/'marker-parent';parent.mkdir();marker=parent/'fixture-pass.json'
        helper.write_pass_marker(marker,identity,0)
        reader=PassMarkerReader(marker,identity)
        assert reader.read()['counter']==0 and reader.advanced_after(0) is None  # equal polling is valid, not advance
        helper.write_pass_marker(marker,identity,1)  # actual os.replace, no FILE inode pin
        assert reader.advanced_after(0)['counter']==1 and reader.advanced_after(1) is None
        for key,value in (('host_epoch','other-epoch'),('instance_id','other-instance'),('pid',90003)):
            helper.write_pass_marker(marker,{**identity,key:value},2)
            try:reader.read()
            except AssertionError:pass
            else:raise AssertionError('Actual reader accepted wrong host tuple')
        helper.write_pass_marker(marker,identity,2);assert reader.read()['counter']==2
        helper.write_pass_marker(marker,identity,1)
        try:reader.read()
        except AssertionError:pass
        else:raise AssertionError('Actual reader accepted counter rollback')
        helper.write_pass_marker(marker,identity,2);assert reader.read()['counter']==2
        # Real filesystem directory replacement at the same path must fail even
        # if the copied public host tuple/counter looks correct. Restore only our
        # exact freshly owned parent after checking this actual reader guard.
        saved=base/'marker-parent-original';parent.rename(saved);parent.mkdir()
        try:
            helper.write_pass_marker(marker,identity,3)
            try:reader.read()
            except AssertionError:pass
            else:raise AssertionError('Actual reader accepted replaced parent directory')
        finally:
            marker.unlink();parent.rmdir();saved.rename(parent)
        assert reader.read()['counter']==2
        helper.write_pass_marker(marker,identity,3,stopped=True)
        try:reader.read()
        except AssertionError:pass
        else:raise AssertionError('Actual reader accepted stopped marker without explicit cleanup permission')
        final=reader.read(allow_stopped=True);assert final['counter']==3 and final['stopped']
        assert not marker.with_suffix('.writing').exists()
        assert set(final)=={'host_epoch','instance_id','pid','counter','stopped'}
        assert not any(word in json.dumps(final) for word in ('credential','lease_token','acquire_nonce'))
        artifact=base/'cpu-artifacts';artifact.mkdir()
        result_path=artifact/RESULT_NAME
        command=conformance_command(sys.executable,artifact/'package/blender_ai_bridge',parent/'admin.credential.json',marker,result_path)
        assert command[-2:]==['--report-file',str(result_path)] and command[command.index('--fixture-pass-file')+1]==str(marker)
        assert command[command.index('--addon-root')+1]==str(artifact/'package')
        host_env={'PYTHONUTF8':'0','PYTHONIOENCODING':'cp1251','KEEP':'unchanged'};original=dict(host_env)
        with patch.object(subprocess,'Popen',return_value=Mock()) as popen:
            spawn_conformance_client(command,host_env,Mock())
            actual=popen.call_args.kwargs['env'];assert actual['PYTHONUTF8']=='1' and actual['PYTHONIOENCODING']=='utf-8'
            assert popen.call_args.args[0]==command and actual is not host_env
        assert host_env==original
        for escaped in (base/RESULT_NAME,artifact/'other-name.json'):
            try:verify_result_path(artifact,escaped)
            except AssertionError:pass
            else:raise AssertionError('Actual report path validator accepted escape/wrong name')
        try:read_durable_report(artifact,result_path)
        except FileNotFoundError:pass
        else:raise AssertionError('Missing durable report accepted')
        complete={'report_complete':True,'ok':True,'contract_tools':12,'missing':[],'invalid_schemas':[],
                  'mismatch_count':0,'mismatches':{},'live_contract_tool_count':7,'live_contract_tool_names':sorted(LIVE_NAMES),
                  'checks':{name:True for name in sorted(CHECK_NAMES)},'failures':[],'unicode_fixture':'left \u2192 right'}
        result_path.write_text(json.dumps(complete,ensure_ascii=False),encoding='utf-8')
        parsed,raw=read_durable_report(artifact,result_path);assert parsed==complete and b'\xe2\x86\x92' in raw
        assert require_complete_report(0,parsed)
        for code,changed in ((1,complete),(0,{**complete,'report_complete':False}),(0,{**complete,'ok':False}),
                             (0,{**complete,'contract_tools':11}),(0,{**complete,'live_contract_tool_count':6}),
                             (0,{**complete,'checks':{}}),(0,{**complete,'checks':{**complete['checks'],'setup':False}}),
                             (0,{**complete,'checks':{'fake_%02d'%index:True for index in range(16)}})):
            try:require_complete_report(code,changed)
            except AssertionError:pass
            else:raise AssertionError('Actual acceptance function accepted nonzero/incomplete/failed/partial coverage')
        for bad in (b'not JSON',b'\xff'):
            result_path.write_bytes(bad)
            try:read_durable_report(artifact,result_path)
            except (ValueError,UnicodeDecodeError):pass
            else:raise AssertionError('Invalid durable report accepted')
        for bad,secret in ((b'{"credential":"known-secret"}','known-secret'),(b'{"lease_token":"private"}',None)):
            try:check_public_output(bad,secret)
            except AssertionError:pass
            else:raise AssertionError('Actual durable byte scanner accepted secret/private transport key')
        result_path.unlink()  # Own CPU fixture only; OwnedRun below requires a fresh target.
        report={'status':'failed','native_run':False,'cleanup':[],'cleanup_errors':[]}
        run=OwnedRun(artifact,parent,report);run.pass_reader=reader
        client=Mock(pid=90001,returncode=0);client.wait.side_effect=OSError('injected owned wait failure');client.poll.return_value=0
        host=Mock(pid=90002,returncode=0);host.wait.return_value=0;host.poll.return_value=0
        run.client=client;run.host=host
        run.clientlog=Mock();run.clientlog.close.side_effect=RuntimeError('injected owned log close failure')
        run.hostlog=Mock()
        atomic(parent/'stopped.json',{'server_stopped':True,'slots_manager_stopped':True,'cleanup_errors':[],
                                     'fixture_pass_stopped':True,'fixture_pass_last':final})
        try:
            try:raise ValueError('primary startup failure')
            finally:run.cleanup()
        except ValueError as exc:assert str(exc)=='primary startup failure'
        else:raise AssertionError('Primary exception was masked')
        host.wait.assert_called_once();host.terminate.assert_not_called();host.kill.assert_not_called()
        run.clientlog.close.assert_called_once();run.hostlog.close.assert_called_once()
        assert (parent/'stop').is_file() and run.report_path.is_file() and len(report['cleanup_errors'])==2
        assert report['fixture_pass_last']==final  # Cleanup used the SAME actual reader, explicitly allowing stopped.
        assert report['status']=='failed'
    print('CONFORMANCE_PREP_SELFCHECK_PASS: external Python only; UTF8 durable report/strict complete+exit0+12/7/16 validation/client-only env+argv/noescape/secret bytes; stateful callback marker, unconfigured env/fresh 7 profiles/TMP aliases/owned cleanup/error preservation; no native startup')
    return 0


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--selfcheck',action='store_true')
    parser.add_argument('--temp-root',type=Path)
    parser.add_argument('--output-root',type=Path)
    parser.add_argument('--zip',type=Path)
    parser.add_argument('--expected-version')
    parser.add_argument('--expected-zip-sha256')
    parser.add_argument('--allow-owned-conformance-window',action='store_true',help='Only after main S3 full cleanup and separate root serial GPU grant')
    parser.add_argument('--blender',type=Path)
    parser.add_argument('--python',default=sys.executable)
    args=parser.parse_args()
    if args.temp_root is None:parser.error('--temp-root must be an explicit existing absolute caller-owned directory')
    if not args.temp_root.is_absolute():parser.error('--temp-root must be absolute')
    if args.output_root is not None and not args.output_root.is_absolute():parser.error('--output-root must be absolute')
    common.native_parent_identity(args.temp_root)
    if args.selfcheck:return selfcheck(args.temp_root)
    if args.output_root is None or args.blender is None:parser.error('--output-root and --blender are explicit native requirements')
    if not (args.allow_owned_conformance_window and args.zip and args.expected_version and args.expected_zip_sha256):
        parser.error('Explicit separate root grant + exact ZIP/version/SHA are mandatory; no automatic native or prepare-only mode')
    if not re.fullmatch('[0-9a-fA-F]{64}',args.expected_zip_sha256):parser.error('Expected SHA256 must contain exactly 64 hexadecimal characters')
    args.addon_root=None
    artifact=args.output_root.absolute();common.create_native_output(artifact);identifier=artifact.name
    base=args.temp_root/('s3-conformance-'+identifier)
    report={'status':'starting','native_run':True,'scope':'separate fresh unconfigured conformance host; never reconfigure an armed shared root',
            'runtime_qualified':False,'runner_pid':os.getpid(),'run_id':identifier,'temp_root':str(args.temp_root),
            'artifact_root':str(artifact),'base':str(base),'artifact':str(artifact),'cleanup':[],'cleanup_errors':[]}
    run=OwnedRun(artifact,base,report)
    try:
        run.save();run.launch(args)
    except BaseException as exc:
        report.update(status='failed',error_type=type(exc).__name__)
        # Do not print native exception text or captured logs; either might carry private data.
    finally:
        run.cleanup()
    print(json.dumps({'report':str(run.report_path),'status':report['status'],'base':str(base)}))
    return 0 if report['status']=='passed' else 1


if __name__=='__main__':raise SystemExit(main())
