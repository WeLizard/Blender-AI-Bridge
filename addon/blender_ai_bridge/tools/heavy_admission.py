# SPDX-License-Identifier: GPL-3.0-or-later
"""Family GPU authority. Control threads never access bpy."""
from contextlib import contextmanager
import hmac
import http.client
import http.server
import json
import secrets
import threading
import time
import uuid


MAX_CONTROL_BYTES = 4 * 1024 * 1024


class Refusal(ValueError):
    pass


class Authority:
    def __init__(self, callback):
        self.lock = threading.RLock()
        self.lease = None
        self.queue = []
        self.capabilities = {}
        self.callback = callback
        self.guard = None
        self.epoch = uuid.uuid4().hex
        self.shared = None
        self.shared_owners = {}
        self.retired = set()
        authority = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                result = {}
                status = 200
                try:
                    if (
                        self.path != "/control"
                        or self.headers.get("Origin")
                        or self.headers.get("Host")
                        != f"127.0.0.1:{self.server.server_port}"
                    ):
                        raise Refusal("CONTROL_AUTH_FAILED")
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_CONTROL_BYTES:
                        raise Refusal("CONTROL_INVALID")
                    value = json.loads(self.rfile.read(length))
                    capability = self.headers.get("Authorization", "")
                    with authority.lock:
                        identity = next(
                            (
                                key
                                for key, secret in authority.capabilities.items()
                                if hmac.compare_digest(capability, "Bearer " + secret)
                            ),
                            None,
                        )
                        if identity is None or value.get("epoch") != authority.epoch:
                            raise Refusal("CONTROL_AUTH_FAILED")
                    action = value.get("action")
                    payload = value.get("payload", {})
                    if action == "acquire":
                        result = authority.acquire(identity, payload["nonce"])
                    elif action == "release":
                        result = authority.release(identity, payload["nonce"])
                    elif action == "enqueue":
                        result = authority.enqueue(
                            identity, payload["nonce"], payload.get("job_id", "")
                        )
                    elif action == "grant":
                        result = authority.grant(identity, payload["nonce"])
                    elif action == "withdraw":
                        result = authority.withdraw(identity, payload["nonce"])
                    else:
                        result = authority.callback(identity, action, payload)
                except Exception as exc:
                    status = 409
                    result = {"error": str(exc)}
                data = json.dumps(result, allow_nan=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (OSError, ConnectionError):
                    pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=self.server.serve_forever, name="bridge-slot-control", daemon=True
        )
        self.thread.start()

    def add(self, identity):
        with self.lock:
            secret = secrets.token_urlsafe(32)
            self.capabilities[identity] = secret
            return {
                "port": self.server.server_port,
                "secret": secret,
                "epoch": self.epoch,
            }

    def _assert_owner_locked(self, identity):
        if identity != "coordinator" and identity not in self.capabilities:
            raise Refusal("GPU_OWNER_NOT_ACTIVE: authenticated owner has exited")

    def enqueue(self, identity, nonce, job_id=""):
        if self.guard is not None:
            self.guard()
        if not isinstance(nonce, str) or len(nonce) != 32:
            raise Refusal("CONTROL_INVALID: nonce")
        ticket = {
            "epoch": self.epoch,
            "owner": identity,
            "job_id": job_id,
            "nonce": nonce,
        }
        with self.lock:
            self._assert_owner_locked(identity)
            existing = next(
                (
                    item
                    for item in self.queue
                    if item["owner"] == identity and item["nonce"] == nonce
                ),
                None,
            )
            if existing and any(existing.get(key) != value for key,value in ticket.items()):
                raise Refusal("OPERATION_CONFLICT: GPU ticket")
            if existing is None and self.lease != {"owner": identity, "nonce": nonce}:
                self.queue.append(ticket)
            return self.position(identity, nonce)

    def position(self, identity, nonce):
        with self.lock:
            if self.lease == {"owner": identity, "nonce": nonce}:
                return {"granted": True, "position": 0}
            for index, item in enumerate(self.queue):
                if item["owner"] == identity and item["nonce"] == nonce:
                    return {"granted": False, "position": index + 1}
            raise Refusal("GPU_TICKET_UNKNOWN")

    def grant(self, identity, nonce, job_id=""):
        if self.shared is not None:
            return self._shared_grant(identity, nonce, job_id)
        if self.guard is not None:
            self.guard()
        with self.lock:
            self._assert_owner_locked(identity)
            state = self.position(identity, nonce)
            if state["granted"]:
                return state
            if (
                self.lease is None
                and self.queue
                and self.queue[0]["owner"] == identity
                and self.queue[0]["nonce"] == nonce
            ):
                self.queue.pop(0)
                self.lease = {"owner": identity, "nonce": nonce}
                return {"granted": True, "position": 0}
            return state

    def withdraw(self, identity, nonce):
        if self.shared is not None:
            return self._shared_withdraw(identity, nonce)
        with self.lock:
            if self.lease == {"owner": identity, "nonce": nonce}:
                return {"cancelled": False, "running": True}
            self.queue[:] = [
                item
                for item in self.queue
                if not (item["owner"] == identity and item["nonce"] == nonce)
            ]
            return {"cancelled": True, "running": False}

    def acquire(self, identity, nonce):
        if self.shared is not None:
            raise Refusal("GPU_FIFO_REQUIRED: acquire is not an execution capability")
        if self.guard is not None:
            self.guard()
        if not isinstance(nonce, str) or len(nonce) != 32:
            raise Refusal("CONTROL_INVALID: nonce")
        with self.lock:
            self._assert_owner_locked(identity)
            if self.lease and self.lease != {"owner": identity, "nonce": nonce}:
                raise Refusal("GPU_BUSY: " + self.lease["owner"])
            self.lease = {"owner": identity, "nonce": nonce}
            return {"acquired": True}

    def release(self, identity, nonce):
        with self.lock:
            if self.shared is not None:
                self.queue[:] = [x for x in self.queue if not (x["owner"]==identity and x["nonce"]==nonce)]
            if self.lease == {"owner": identity, "nonce": nonce}:
                self.lease = None
            elif self.lease:
                raise Refusal("GPU_OWNERSHIP_UNKNOWN")
            return {"released": True}

    def exited(self, identity):
        with self.lock:
            self.retired.add(identity)
            self.capabilities.pop(identity, None)
            owner = self.shared_owners.get(identity)
            if self.shared is None:
                if self.lease and self.lease["owner"] == identity: self.lease = None
                self.queue[:] = [item for item in self.queue if item["owner"] != identity]
                return
        # Caller has retained Popen.wait + joined drainer. Filesystem proof is
        # still checked against the exact armed lifetime file, outside family lock.
        if owner and not self.shared.recover(owner)["exit_proven"]:
            raise Refusal("GPU_RETIRING: lifetime still held")
        with self.lock:
            if self.lease and self.lease["owner"] == identity: self.lease = None
            self.queue[:] = [item for item in self.queue if item["owner"] != identity]
            self.shared_owners.pop(identity,None)

    @classmethod
    def local(cls):
        value=cls.__new__(cls)
        value.lock=threading.RLock();value.lease=None;value.queue=[]
        value.capabilities={};value.guard=None;value.epoch=uuid.uuid4().hex
        value.shared=None;value.shared_owners={};value.retired=set()
        return value

    def configure_shared(self, scheduler, coordinator):
        with self.lock:
            self.shared=scheduler
            self.shared_owners["coordinator"]=dict(coordinator)

    def register_shared_owner(self, identity, owner):
        with self.lock:
            self._assert_owner_locked(identity)
            if identity in self.retired: raise Refusal("GPU_OWNER_RETIRED")
            self.shared_owners[identity]=dict(owner)

    def _shared_grant(self, identity, nonce, job_id=""):
        from . import gpu_config
        if gpu_config._STATE is not None:
            gpu_config.require()
            gpu_config.refresh_prior()
        if self.guard is not None: self.guard()
        with self.lock:
            self._assert_owner_locked(identity)
            if identity in self.retired: raise Refusal("GPU_OWNER_RETIRED")
            item=next((x for x in self.queue if x["owner"]==identity and x["nonce"]==nonce),None)
            owner=self.shared_owners.get(identity)
            if owner is None: raise Refusal("GPU_OWNER_NOT_ARMED")
            owner=dict(owner);epoch=self.epoch;shared=self.shared
            if item is None:
                saved_identity={"scheduler_epoch":shared.epoch, **owner,
                                "task_id":job_id or nonce,"reservation_nonce":nonce}
            else:
                if item.get("publishing"): return {"granted":False,"pending":True}
                if self.queue[0] is not item: return {"granted":False,"position":self.queue.index(item)+1}
                if self.lease and self.lease != {"owner":identity,"nonce":nonce}: return {"granted":False}
                generation=item.get("generation",0)+1
                item.update(publishing=True,generation=generation)
                epoch=self.epoch
        if item is None:
            # A concurrent withdrawal may remove the local head before a newer
            # manager generation polls. Only its exact durable terminal receipt
            # can reconcile it; absence must never enqueue or grant new work.
            try:
                state=shared.status_identity(saved_identity)["state"]
            except ValueError as exc:
                if str(exc)!="GPU_RESERVATION_UNKNOWN": raise
                raise Refusal("GPU_TICKET_UNKNOWN") from exc
            with self.lock:
                self._assert_owner_locked(identity)
                if (self.epoch!=epoch or self.shared is not shared or identity in self.retired
                        or self.shared_owners.get(identity)!=owner):
                    raise Refusal("GPU_OWNER_RETIRED")
                if state not in {"finished","cancelled","exit_proven"}:
                    raise Refusal("GPU_TICKET_UNKNOWN")
                return {"granted":False,"execution":None,"terminal":state}
        ticket=None
        try:
            self.shared.recover_all()
            ticket=self.shared.enqueue(owner,item["job_id"] or nonce,nonce=nonce)
            offered=self.shared.offer(ticket)
            with self.lock:
                valid=(self.epoch==epoch and item in self.queue and item.get("generation")==generation
                       and identity not in self.retired and (identity=="coordinator" or identity in self.capabilities)
                       and not item.get("cancel_intent"))
                if valid:
                    item["shared_ticket"]=ticket
                    if offered["offered"]: self.lease={"owner":identity,"nonce":nonce}
                    terminal=offered["state"] if offered["state"] in {"finished","cancelled","exit_proven"} else None
                    if terminal:
                        self.queue.remove(item)
                        if self.lease=={"owner":identity,"nonce":nonce}: self.lease=None
                    return {"granted":offered["offered"],"execution":ticket if offered["offered"] else None,"terminal":terminal}
            # Stale in-flight publication never resurrects an owner or cancelled head.
            cancelled=self.shared.cancel(ticket)
            terminal=cancelled["state"] if cancelled["state"] in {"finished","cancelled","exit_proven"} else None
            if terminal:
                with self.lock:
                    if item in self.queue:self.queue.remove(item)
                    if self.lease=={"owner":identity,"nonce":nonce}:self.lease=None
            return {"granted":False,"pending":False,"terminal":terminal}
        finally:
            with self.lock:
                if item.get("generation")==generation: item["publishing"]=False

    def _shared_withdraw(self, identity, nonce):
        with self.lock:
            item=next((x for x in self.queue if x["owner"]==identity and x["nonce"]==nonce),None)
            if item is None: return {"cancelled":True,"running":False}
            item["cancel_intent"]=True
            owner=self.shared_owners.get(identity)
            if owner is None: raise Refusal("GPU_OWNER_NOT_ARMED")
        # Enqueue is idempotent for this nonce, including when publication races.
        ticket=self.shared.enqueue(owner,item["job_id"] or nonce,nonce=nonce)
        result=self.shared.cancel(ticket)
        running=result["state"] not in {"cancelled","finished","exit_proven"}
        with self.lock:
            if not running:
                if item in self.queue: self.queue.remove(item)
                if self.lease=={"owner":identity,"nonce":nonce}: self.lease=None
        return {"cancelled":not running,"running":running}

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def request(control, action, payload=None, timeout=3):
    connection = http.client.HTTPConnection(
        "127.0.0.1", control["port"], timeout=timeout
    )
    try:
        body = json.dumps(
            {"epoch": control["epoch"], "action": action, "payload": payload or {}},
            allow_nan=False,
        )
        if len(body.encode("utf-8")) > MAX_CONTROL_BYTES:
            raise Refusal(
                "CONTROL_PAYLOAD_TOO_LARGE: bounded control message limit exceeded"
            )
        connection.request(
            "POST",
            "/control",
            body=body,
            headers={
                "Authorization": "Bearer " + control["secret"],
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        raw = response.read(MAX_CONTROL_BYTES + 1)
        if len(raw) > MAX_CONTROL_BYTES:
            raise Refusal(
                "CONTROL_PAYLOAD_TOO_LARGE: bounded control response limit exceeded"
            )
        data = json.loads(raw)
        if response.status != 200:
            raise Refusal(data.get("error", "CONTROL_FAILED"))
        return data
    finally:
        connection.close()


@contextmanager
def claim(authority=None, control=None, identity="coordinator"):
    """FIFO synchronous admission. Offers are activated only by this worker."""
    nonce=uuid.uuid4().hex
    if control: request(control,"enqueue",{"nonce":nonce})
    else: authority.enqueue(identity,nonce)
    while True:
        grant=(request(control,"grant",{"nonce":nonce}) if control else authority.grant(identity,nonce))
        if grant["granted"]: break
        if grant.get("terminal"): raise Refusal("GPU_RESERVATION_TERMINAL: "+grant["terminal"])
        time.sleep(0.05)
    try:
        if grant.get("execution"):
            from . import gpu_config
            shared=gpu_config.require()
            if shared is None: raise Refusal("GPU_CONFIG_CHANGED_RESTART_REQUIRED")
            with shared["owner"].execution(grant["execution"]): yield
        else:
            yield
    finally:
        if control: request(control,"release",{"nonce":nonce})
        else: authority.release(identity,nonce)
