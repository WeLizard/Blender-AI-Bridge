# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded journal browsing and cooperative *owned-child* cancellation.

No bpy, PID adoption, filesystem cleanup, result certification or source edits.
The hosting module serializes these functions on Blender's main thread. A cancel
request is durable before signalling; a cancelled receipt follows confirmed exit
AND completion of the log drainer. No wait/join here blocks the Blender UI.
"""
import copy
import subprocess
import time

TERMINATE_GRACE = 3.0
STOP_DIAGNOSTIC_AFTER = 9.0
MAX_DIRECTORY_ENTRIES = 4096
MAX_PAGE_RECORD_BYTES = 64 * 1024 * 1024
FINAL = frozenset({"verified", "rejected", "failed", "accepted", "cancelled"})


def list_jobs(db, active, epoch, refusal, limit=20, after_job_id="",owner_filter=None):
    """Page authenticated receipts, not live or independently reverified results."""
    if type(limit) is not int or not 1 <= limit <= 50:
        raise refusal("INVALID_INPUT", "limit must be an integer in [1, 50]")
    if not isinstance(after_job_id, str):
        raise refusal("INVALID_INPUT", "after_job_id must be empty or a journal job id")
    if after_job_id:
        try:
            db.directory(after_job_id)
        except ValueError as exc:
            raise refusal("INVALID_INPUT", str(exc)) from exc
    names = []
    # Bound enumeration before sorting; arbitrary/broken subdirectories are not
    # silently skipped. A dedicated root is required by the existing Store.
    for index, path in enumerate(db.root.iterdir()):
        if index >= MAX_DIRECTORY_ENTRIES:
            raise refusal("LIMIT_EXCEEDED", "Candidate root exceeds directory scan budget")
        if path.is_symlink():
            raise refusal("INTEGRITY_ERROR", "Symlinks in candidate storage are unsupported")
        if path.is_dir() and path.name != ".recovery":
            db.directory(path.name)
            if path.name > after_job_id:
                names.append(path.name)
    items = []
    consumed = 0
    more = False
    for name in sorted(names):
        path = db.path(name)
        if path.is_symlink():
            raise refusal("INTEGRITY_ERROR", "Symlink job records are unsupported")
        consumed += path.stat().st_size
        if consumed > MAX_PAGE_RECORD_BYTES:
            raise refusal("LIMIT_EXCEEDED", "Page scan exceeds record byte budget; use a smaller limit")
        record = db.read(name)
        if owner_filter is not None and not owner_filter(record):continue
        if record.get("kind") != "translate":
            continue
        if len(items) == limit:
            more = True
            break
        # No before-state, payload, key, nonce, output path, process id or raw log.
        item = {key: copy.deepcopy(record[key]) for key in
                ("job_id", "creator", "state", "verdict", "target", "delta_xyz", "exit_code",
                 "cancel_requested", "cancel_phase") if key in record}
        item["source_session_matches"] = record.get("source", {}).get("epoch") == epoch
        item["process_owned"] = name in active
        items.append(item)
    return {"items": items, "has_more": more,
            "next_after_job_id": items[-1]["job_id"] if more else None,
            "order": "job_id_lexicographic", "status_basis": "authenticated_journal_only",
            "results_revalidated": False, "consistent_snapshot": False}


def _write_phase(db, record, phase, error=None):
    changed = record.get("cancel_phase") != phase
    record["cancel_phase"] = phase
    if error is not None and record.get("cancel_error") != error:
        record["cancel_error"] = error
        changed = True
    if changed:
        db.write(record)


def refresh_cancel(db, record, active, refusal):
    """One nonblocking poll. Never use a persisted PID as process ownership."""
    job_id = record["job_id"]
    owned = active.get(job_id)
    if owned is None:
        if record["state"] == "cancelled":
            return record
        record.update(state="interrupted", verdict="not_verified",
                      cancel_phase="ownership_unknown",
                      cancel_error="Process ownership was lost; cancellation is unconfirmed")
        db.write(record)
        return record
    process, reader = owned["process"], owned["reader"]
    now = time.monotonic()
    started = owned.setdefault("cancel_started", now)
    code = process.poll()
    if record["state"] == "cancelled" and code is None:
        raise refusal("INTEGRITY_ERROR", "Cancelled journal record still has a live owned child")
    if code is None:
        signal = None
        if not owned.get("cancel_terminate_attempted"):
            owned["cancel_terminate_attempted"] = True
            signal = "terminate"
        elif now - started >= TERMINATE_GRACE and not owned.get("cancel_kill_attempted"):
            owned["cancel_kill_attempted"] = True
            signal = "kill"
        if signal:
            try:
                getattr(process, signal)()
                _write_phase(db, record, signal + "_requested")
            except OSError as exc:
                _write_phase(db, record, "signal_failed", type(exc).__name__ + ": " + str(exc))
        code = process.poll()
    if code is None:
        if now - started >= STOP_DIAGNOSTIC_AFTER:
            _write_phase(db, record, "stop_unconfirmed", "Child exit is not confirmed; admission remains blocked")
        return record
    # poll() normally reaps the child; wait(0) also covers Windows handle state.
    try:
        code = process.wait(timeout=0)
    except subprocess.TimeoutExpired:
        _write_phase(db, record, "exit_unconfirmed")
        return record
    reader.join(timeout=0)
    if reader.is_alive():
        error = "Child exited but log reader is still active; admission remains blocked" if now - started >= STOP_DIAGNOSTIC_AFTER else None
        _write_phase(db, record, "draining_log", error)
        return record
    # Preserve files for diagnosis. In particular, an already-written candidate
    # is not automatically verified or accepted when cancellation wins the race.
    if record["state"] != "cancelled":
        record.update(state="cancelled", verdict="not_verified", exit_code=code,
                      cancel_requested=True, cancel_phase="stopped")
        record.pop("cancel_error", None)
        db.write(record)
    # Keep ownership if the durable final write failed. A later poll can retry.
    active.pop(job_id, None)
    return record


def cancel_job(db, record, active, refresh, refusal):
    """Idempotent by job_id: cancel only a running job owned by this Host."""
    if record.get("kind") != "translate":
        raise refusal("INVALID_INPUT", "Only translation job ids can be cancelled")
    job_id = record["job_id"]
    if record["state"] in {"cancelling", "cancelled"}:
        return refresh_cancel(db, record, active, refusal)
    if record["state"] in FINAL:
        owned = active.get(job_id)
        if owned is not None and (owned["process"].poll() is None or owned["reader"].is_alive()):
            raise refusal("INTEGRITY_ERROR", "Terminal receipt still owns an unsettled child; admission remains blocked")
        # Do not discard finished evidence or undo a published asset.
        return record
    if record["state"] != "running":
        code = "OWNERSHIP_UNKNOWN" if record["state"] in {"preparing", "interrupted"} else "NOT_CANCELLABLE"
        raise refusal(code, "Job is " + record["state"] + "; no process will be adopted or signalled")
    owned = active.get(job_id)
    if owned is None:
        # Retain the existing interrupted/lost-ownership semantics and blocker.
        refresh(db, record)
        raise refusal("OWNERSHIP_UNKNOWN", "No owned process handle; stored PID is not cancellation authority")
    if owned["process"].poll() is not None:
        # Completion wins, but a drainer may still be finishing. Never block UI.
        owned["process"].wait(timeout=0)
        owned["reader"].join(timeout=0)
        if owned["reader"].is_alive():
            return record
        return refresh(db, record)
    record.update(state="cancelling", verdict="not_verified", cancel_requested=True,
                  cancel_phase="requested")
    db.write(record)  # Must succeed before the first signal.
    return refresh_cancel(db, record, active, refusal)
