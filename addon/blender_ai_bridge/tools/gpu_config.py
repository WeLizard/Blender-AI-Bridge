# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit portable shared GPU root; configured failures never fall back."""
import json
import hashlib
import os
from pathlib import Path
import threading
from . import candidate_config
from .candidate_store import atomic

ENV = "BLENDER_AI_BRIDGE_SHARED_GPU_ROOT"
FILENAME = "blender_ai_bridge_gpu.json"
_STATE = None
_LOCK = threading.RLock()


def _read(path):
    if not path.exists(): return {"version": 1, "shared_gpu_root": ""}
    if path.stat().st_size > 65536: raise ValueError("GPU_CONFIG_INVALID: oversized config")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value,dict) or set(value)!={"version","shared_gpu_root"} or
            type(value["version"]) is not int or value["version"]!=1 or not isinstance(value["shared_gpu_root"],str)):
        raise ValueError("GPU_CONFIG_INVALID: schema")
    return value


def _raw(path):
    value=_read(path)
    if ENV in os.environ and not os.environ[ENV]: raise ValueError("GPU_CONFIG_INVALID: empty explicit environment root")
    return os.environ[ENV] if ENV in os.environ else value["shared_gpu_root"]


def _overlap(a,b):
    return a==b or a in b.parents or b in a.parents


def validate_overlap(value, other):
    if value and other and _overlap(candidate_config.absolute_root(value),candidate_config.absolute_root(other)):
        raise ValueError("GPU_CONFIG_INVALID: shared GPU and candidate/slot roots overlap")


def _other_roots(config_directory):
    values=[]
    for env,filename,field in (("BLENDER_AI_BRIDGE_CANDIDATE_ROOT",candidate_config.FILENAME,"candidate_storage_root"),
                              ("BLENDER_AI_BRIDGE_SLOT_ROOT","blender_ai_bridge_slots.json","slot_storage_root")):
        if env in os.environ: raw=os.environ[env]
        else:
            path=config_directory/filename
            if not path.exists(): raw=""
            else:
                if path.stat().st_size>65536: raise ValueError("GPU_CONFIG_INVALID: oversized related config")
                document=json.loads(path.read_text(encoding="utf-8"))
                raw=document[field]
                if not isinstance(raw,str): raise ValueError("GPU_CONFIG_INVALID: related root")
        if raw: values.append(raw)
    return values


def validate_root(value, path):
    root=candidate_config.absolute_root(value)
    for other in _other_roots(path.parent): validate_overlap(str(root),other)
    return root


def config_path():
    # Called only during main-thread bootstrap or preference UI, never admission IO.
    import bpy
    directory=bpy.utils.user_resource("CONFIG")
    if not directory or not Path(directory).is_absolute(): raise ValueError("GPU_CONFIG_INVALID: CONFIG unavailable")
    return Path(directory)/FILENAME


def initialize(path=None, family_epoch=None, worker_epoch=None):
    global _STATE
    with _LOCK:
        if _STATE is not None: return
        path=Path(path) if path else config_path()
        state={"path":path,"raw":None,"scheduler":None,"owner":None,"authority":None,"prior":None,"join_failed":None,"configured":ENV in os.environ or path.exists(),"identity_args":(family_epoch,worker_epoch),"error":None}
        _STATE=state
        from . import worker_admission
        worker_admission.register("shared_gpu",unintegrated_async_blocker)
        try:
            raw=_raw(path);state["raw"]=raw
            state["configured"]=bool(raw) or ENV in os.environ
            if not raw: return
            root=validate_root(raw,path)
            from .gpu_scheduler import Scheduler
            from .gpu_worker import process_owner
            scheduler=Scheduler(root)
            prior=PriorSources(path.parent)
            state["prior"]=prior
            state["scheduler"]=scheduler
            prior.refresh(scheduler)
            scheduler.recover_all()
            state["scheduler"]=scheduler
            state["owner"]=process_owner(scheduler,family_epoch,worker_epoch)
        except Exception as exc:
            if str(exc).startswith("GPU_PRIOR_INVENTORY_INCOMPLETE"):
                state["join_failed"]=str(exc)
            else:state["error"]=str(exc)


def require():
    state=_STATE
    if state is None: raise ValueError("GPU_NOT_INITIALIZED")
    if state.get("reconfiguring"): raise ValueError("GPU_ROOT_RECONFIGURING: no new shared offers")
    if state["error"]: raise ValueError("GPU_ADMISSION_BLOCKED: "+state["error"])
    try:
        raw=_raw(state["path"])
        if raw!=state["raw"]: raise ValueError("GPU_CONFIG_CHANGED_RESTART_REQUIRED")
        if raw:
            root=validate_root(raw,state["path"])
            if root!=state["scheduler"].root: raise ValueError("GPU_ROOT_PINNED_RESTART_REQUIRED")
    except Exception as exc:
        state["error"]=str(exc)
        raise ValueError("GPU_ADMISSION_BLOCKED: "+str(exc)) from exc
    if raw and state.get("join_failed"):
        state["prior"].refresh(state["scheduler"])
        from .gpu_worker import process_owner
        if state["owner"] is None:state["owner"]=process_owner(state["scheduler"],*state["identity_args"])
        state["join_failed"]=None
    return state if raw else None


def unintegrated_async_blocker():
    state=_STATE
    if state and (state.get("configured") or state.get("error") or state.get("reconfiguring")):
        return "SHARED_GPU_UNINTEGRATED_ASYNC_FORBIDDEN"
    return None


def refresh_prior():
    state=require()
    if state and state.get("prior"):
        try:state["prior"].refresh(state["scheduler"])
        except ValueError as exc:
            if str(exc).startswith("GPU_PRIOR_INVENTORY_INCOMPLETE"):state["join_failed"]=str(exc)
            raise


def local_authority():
    state=require()
    if state is None: return None
    with _LOCK:
        if state["authority"] is None:
            from .heavy_admission import Authority
            state["authority"]=Authority.local()
            state["authority"].configure_shared(state["scheduler"],state["owner"].identity)
        return state["authority"]


def status():
    state=_STATE
    if state is None: return {"scope":"participating_bridge_runtimes","enabled":False,"blocked":False,"protocol":1}
    try:
        active=require()
        return {"scope":"participating_bridge_runtimes","enabled":bool(active),"blocked":bool(active["scheduler"].last_error or (active.get("prior") and active["prior"].blocked)),"protocol":1,
                "coverage":{"gpu_sync":["render_viewport","render_scene_image","capture_views"],"managed_batches":True,
                            "raw_python":False,"async_descendants":False,"default":"deny"}} if active else {
                                "scope":"participating_bridge_runtimes","enabled":False,"blocked":False,"protocol":1}
    except Exception:
        return {"scope":"participating_bridge_runtimes","enabled":True,"blocked":True,"protocol":1}


def validate_other_change(value):
    path=_STATE["path"] if _STATE else config_path()
    raw=_raw(path)
    validate_overlap(raw,value)
    if _STATE and _STATE["raw"]: validate_overlap(_STATE["raw"],value)


def _assert_local_quiescence(state):
    import sys
    slots=sys.modules.get(__package__+".slots")
    if slots and (getattr(slots,"CHILD",None) or getattr(slots,"INITIALIZATION_ERROR",None)):
        raise ValueError("GPU_ROOT_CHANGE_BLOCKED: managed ownership is unresolved")
    manager=getattr(slots,"MANAGER",None) if slots else None
    authorities=[state.get("authority")] if state else []
    if manager:authorities.append(manager.authority)
    seen=set()
    for authority in authorities:
        if authority is None or id(authority) in seen:continue
        seen.add(id(authority))
        with authority.lock:
            if authority.queue or authority.lease:
                raise ValueError("GPU_BUSY: local GPU head is pending, publishing or offered")
            if manager and authority is manager.authority and (manager.active or getattr(manager,"cleanup_tasks",{})):
                raise ValueError("GPU_BUSY: close retained managed slots before changing shared root")
    # Existing local journal reads are deliberately outside every family mutex.
    if manager:
        if manager.unresolved() or any(job["state"] not in {"completed","failed","cancelled","crashed"} for job in manager.jobs()):
            raise ValueError("GPU_ROOT_CHANGE_BLOCKED: unresolved managed journal")


def set_root(value):
    path=config_path()
    previous=_read(path)
    if not isinstance(value,str): raise ValueError("GPU_CONFIG_INVALID: root string required")
    if value==previous["shared_gpu_root"]:return
    if value:validate_root(value,path)
    state=_STATE
    if state and (state.get("error") or state.get("join_failed") or
                  (state.get("scheduler") is not None and state.get("owner") is None) or
                  (state.get("raw") and state.get("scheduler") is None)):
        raise ValueError("GPU_ROOT_CHANGE_BLOCKED: original shared admission is unresolved")
    if state is None and previous["shared_gpu_root"]:
        raise ValueError("GPU_ROOT_CHANGE_BLOCKED: initialize and verify the original root first")
    with _LOCK:
        if state and state.get("reconfiguring"):raise ValueError("GPU_BUSY: root change already pending")
        if state:state["reconfiguring"]=True
    try:
        _assert_local_quiescence(state)
        if state and state.get("scheduler"):
            # No family lock is held across global filesystem transactions.
            if state["scheduler"].family_busy(state["owner"].identity["family_epoch"]):
                raise ValueError("GPU_BUSY: finish participating work first")
            if state["scheduler"].prior_records():
                raise ValueError("GPU_ROOT_CHANGE_BLOCKED: original work completion is unresolved")
        _assert_local_quiescence(state)
        if _STATE is not state:raise ValueError("GPU_ROOT_CHANGE_BLOCKED: runtime identity changed")
        path.parent.mkdir(parents=True,exist_ok=True)
        atomic(path,{"version":1,"shared_gpu_root":value})
        if state:state["configured"]=state.get("configured",False) or bool(value) or ENV in os.environ
    except (ValueError,OSError) as exc:
        if str(exc).startswith(("GPU_BUSY","GPU_ROOT_CHANGE_BLOCKED")):raise
        raise ValueError("GPU_ROOT_CHANGE_BLOCKED: original root could not be verified") from exc
    finally:
        if state:state["reconfiguring"]=False


class PriorSources:
    """Captured producer roots. Incomplete inventories fail this join, never invent jobs."""
    ACTIVE_LIMIT=32
    DIRECTORY_LIMIT=4096
    SOURCE_BYTES=256*1024
    INVENTORY_BYTES=8*1024*1024

    def __init__(self, config_directory, *, render_module=None, candidate_module=None, comfy_module=None):
        if render_module is None:
            from . import render_jobs as render_module
        if candidate_module is None:
            from . import candidate_tasks as candidate_module
        if comfy_module is None:
            from . import comfy_bridge as comfy_module
        self.render=render_module;self.candidate=candidate_module;self.comfy=comfy_module
        self.sources=[];self.setup_errors=[];self.retained={};self.blocked=False;self.refresh_lock=threading.Lock()
        self.sources.append(self.source("legacy_render",Path(self.render.JOB_ROOT)))
        try:
            db=getattr(self.candidate,"_STORE",None)
            raw=str(db.root) if db else (os.environ["BLENDER_AI_BRIDGE_CANDIDATE_ROOT"] if "BLENDER_AI_BRIDGE_CANDIDATE_ROOT" in os.environ else candidate_config.get_root())
            if raw:self.sources.append(self.source("candidate",candidate_config.absolute_root(raw)))
        except Exception as exc:self.setup_errors.append("candidate config: "+type(exc).__name__)
        self.sources.append(self.source("comfy",Path(self.comfy._owned_prompt_state())))

    @staticmethod
    def source(kind,path):
        path=Path(path).resolve()
        return {"kind":kind,"path":path,"namespace":hashlib.sha256((kind+"\0"+str(path)).encode()).hexdigest()}

    @staticmethod
    def identity(source,original_id,kind=None):
        original_id=str(original_id)
        if not 1<=len(original_id)<=128:original_id=hashlib.sha256(original_id.encode()).hexdigest()
        return {"source_namespace":source["namespace"],"original_id":original_id,"kind":kind or source["kind"]}

    def entry(self,source,original_id,reason,kind=None):
        identity=self.identity(source,original_id,kind)
        # Producer job/submission IDs are immutable generations, not progress labels.
        digest=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
        return {"identity":identity,"state":"prior_work_blocker","evidence_digest":digest,"unknown_reason":str(reason)[:256]}

    def read_raw(self,path,limit=None,account=True):
        limit=limit or self.SOURCE_BYTES
        limit=min(limit,self.SOURCE_BYTES)
        if account:limit=min(limit,max(0,self.INVENTORY_BYTES-self.bytes_read))
        with Path(path).open("rb") as handle:raw=handle.read(limit+1)
        if account:self.bytes_read+=len(raw)
        if len(raw)>limit:raise ValueError("bounded inventory bytes incomplete")
        return raw

    def read(self,path,limit=None,account=True):
        raw=self.read_raw(path,limit,account)
        return json.loads(raw.decode("utf-8"),parse_constant=lambda value:(_ for _ in ()).throw(ValueError("nonfinite source JSON")))

    def capture(self,source,mapping,identified,errors):
        import subprocess
        from itertools import islice
        entries=list(islice(mapping.items(),self.ACTIVE_LIMIT+1))
        if len(entries)>self.ACTIVE_LIMIT:errors.append("retained handle inventory incomplete")
        # Inspect the bounded sentinel too: a live 33rd handle is not silently ignored.
        for identifier,value in entries:
            process=value.get("process") if isinstance(value,dict) else value
            reader=value.get("reader") if isinstance(value,dict) else None
            if not isinstance(process,subprocess.Popen):
                errors.append("unsupported original retained handle");continue
            key=(source["namespace"],str(identifier))
            if key not in self.retained and len(self.retained)>=128:
                errors.append("retained evidence capacity");continue
            self.retained[key]=(process,reader)
            if process.poll() is None:
                record=self.entry(source,identifier,"Original retained process remains alive")
                identified[tuple(record["identity"].values())]=record

    def candidate_reader(self,source):
        from .candidate_store import verify
        root=source["path"]
        with (root/".journal-key").open("rb") as handle:key=handle.read(33)
        if len(key)!=32:raise ValueError("candidate signing key unavailable")
        outer=self
        class Reader:
            def read(self,identifier,limit=20*1024*1024,account=False):
                record=verify(outer.read(root/identifier/"job.json",limit,account),key)
                if record.get("job_id")!=identifier:raise ValueError("candidate receipt identity mismatch")
                return record
        return Reader()

    def snapshot(self):
        from itertools import islice
        self.bytes_read=0;identified={};errors=list(self.setup_errors)
        # Live retained original handles are stronger than all journal labels.
        for source in self.sources:
            if source["kind"]!="comfy":
                module=self.render if source["kind"]=="legacy_render" else self.candidate
                self.capture(source,module.ACTIVE,identified,errors)
        for source in self.sources:
            path=source["path"];kind=source["kind"]
            try:
                if not path.exists():continue  # Never clears an already published specific job.
                if kind=="comfy":
                    document=self.read(path)
                    if not isinstance(document,dict):raise ValueError("malformed own prompt journal")
                    # Bounded by JSON byte budget, not historical row count.
                    for identifier,status in document.items():
                        if status in {"pending","unknown"}:
                            record=self.entry(source,identifier,"Known own Comfy outcome unresolved",kind="comfy" if status=="pending" else "comfy_unknown")
                            identified[tuple(record["identity"].values())]=record
                        elif status not in {"terminal","resolved","rejected"}:errors.append("unknown own Comfy status")
                    continue
                entries=list(islice(path.iterdir(),self.DIRECTORY_LIMIT+1))
                if len(entries)>self.DIRECTORY_LIMIT:errors.append("producer directory inventory incomplete")
                db=None
                for directory in entries[:self.DIRECTORY_LIMIT]:
                    if not directory.is_dir():continue  # Operation indexes/metadata are not jobs.
                    if not (directory/"job.json").is_file() and not (kind=="legacy_render" and (directory/"job.v2.json").is_file()):continue
                    identifier=directory.name
                    try:
                        if kind=="candidate" and db is None:db=self.candidate_reader(source)
                        if db:
                            record=db.read(identifier,self.SOURCE_BYTES,True)
                        else:
                            from .candidate_store import read_legacy_record
                            record=read_legacy_record(path,identifier,read_raw=self.read_raw)
                            if record is None: raise ValueError("producer record unavailable")
                        if db and record.get("kind")=="accept":continue
                        if db and record.get("kind")!="translate":
                            errors.append("unknown candidate record kind");continue
                        state=record.get("state" if db else "status")
                        terminal={"verified","rejected","failed","accepted","cancelled"} if db else {"completed","failed","cancelled","timeout"}
                        if state not in terminal:
                            item=self.entry(source,identifier,"Original own work is "+str(state))
                            identified[tuple(item["identity"].values())]=item
                    except Exception as exc:
                        errors.append("original record read incomplete: "+type(exc).__name__)
                        item=self.entry(source,identifier,"Original identified job record is unreadable")
                        identified[tuple(item["identity"].values())]=item
            except Exception as exc:errors.append("source inventory incomplete: "+type(exc).__name__)
        return {"identified_records":list(identified.values()),"complete":not errors,"errors":errors}

    def refresh(self,scheduler):
        with self.refresh_lock:return self._refresh(scheduler)

    def _refresh(self,scheduler):
        import subprocess
        from .gpu_worker import PriorCompletion
        inventory=self.snapshot()
        scheduler.publish_prior(inventory["identified_records"])
        sources={s["namespace"]:s for s in self.sources}
        for record in scheduler.prior_records(set(sources)):
            identity=record["identity"];source=sources[identity["source_namespace"]];proof=None
            try:
                retained=self.retained.get((identity["source_namespace"],identity["original_id"]))
                if retained:proof=PriorCompletion.owned_exit(identity,record["evidence_digest"],*retained)
                elif identity["kind"]=="candidate":proof=PriorCompletion.candidate_receipt(identity,record["evidence_digest"],self.candidate_reader(source))
                elif identity["kind"]=="comfy":proof=PriorCompletion.comfy_history(identity,record["evidence_digest"],self.comfy.BASE_URL)
                if proof:scheduler.resolve_prior(identity,proof)
            except (ValueError,OSError,TimeoutError,subprocess.TimeoutExpired):pass
        self.blocked=bool(scheduler.prior_records())
        if not inventory["complete"]:raise ValueError("GPU_PRIOR_INVENTORY_INCOMPLETE: "+"; ".join(inventory["errors"][:3]))
