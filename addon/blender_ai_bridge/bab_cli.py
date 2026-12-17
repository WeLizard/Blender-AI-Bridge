#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""bab: command-line client for Blender AI Bridge (standard library only).

Talks to the running add-on over the same authenticated loopback HTTP as the MCP
proxy (bridge_client.py), without an MCP client. Every invocation is a new
process; a stable client key keeps the scene pin and the write lease between calls.

Output is JSON on stdout. Exit codes: 0 ok, 1 the tool reported an error,
2 bad command line or arguments, 3 bridge unreachable or transport/RPC error,
4 the call needs a write lease (run `bab lease acquire`).
"""

from __future__ import annotations

import argparse
import base64
import difflib
import hashlib
import importlib.util
import json
import os
import re
import sys
import uuid
from pathlib import Path


def _load_core():
    """bridge_client.py sits next to this file; the CLI runs as a script, not a package."""
    if __package__:
        from . import bridge_client
        return bridge_client
    spec = importlib.util.spec_from_file_location(
        "blender_ai_bridge_client", Path(__file__).resolve().with_name("bridge_client.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


core = _load_core()

EXIT_OK, EXIT_TOOL_ERROR, EXIT_USAGE, EXIT_BRIDGE, EXIT_LEASE = 0, 1, 2, 3, 4
LEASE_HINT = ("run `bab lease acquire` (observe_write_context + write_lease_acquire), retry, "
              "then `bab lease release`; reads need no lease")


class UsageError(Exception):
    pass


def version():
    manifest = Path(__file__).resolve().with_name("blender_manifest.toml")
    try:
        match = re.search(r'^version\s*=\s*"([^"]+)"', manifest.read_text(encoding="utf-8"), re.M)
    except OSError:
        match = None
    return match.group(1) if match else "unknown"


def state_dir():
    return core.DISCOVERY_DIR / "cli"


def _atomic_write(path, payload):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def resolve_client_key(explicit=None):
    """--client-key, then BLENDER_AI_BRIDGE_CLIENT_KEY, then the persistent default key."""
    key = explicit if explicit is not None else os.environ.get("BLENDER_AI_BRIDGE_CLIENT_KEY")
    if key is not None:
        try:
            return core.validate_client_key(key), "explicit" if explicit is not None else "environment"
        except ValueError as exc:
            raise UsageError(str(exc)) from None
    path = state_dir() / "client-key"
    try:
        stored = path.read_text(encoding="utf-8").strip()
        if stored:
            return core.validate_client_key(stored), "default"
    except (OSError, ValueError):
        pass
    key = "bab-" + uuid.uuid4().hex[:16]
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(key + "\n")
    except FileExistsError:
        # Another bab process created it first: use that key.
        return core.validate_client_key(path.read_text(encoding="utf-8").strip()), "default"
    return key, "default"


class StateStore:
    """Per-client-key state that must outlive one process: selection, lease, acquire nonces.

    The lease context is a bearer secret for the write lease, kept next to the
    discovery records that already hold the bridge tokens. It is never printed.
    """

    def __init__(self, client_key):
        digest = hashlib.sha256(client_key.encode("utf-8")).hexdigest()[:32]
        self.path = state_dir() / (digest + ".json")

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def update(self, change):
        data = self.load()
        change(data)
        _atomic_write(self.path, data)

    def lease(self, instance_id, host_epoch):
        entry = (self.load().get("leases") or {}).get(str(instance_id))
        if not isinstance(entry, dict) or entry.get("host_epoch") != host_epoch:
            return {}, {}
        context = entry.get("context") if isinstance(entry.get("context"), dict) else {}
        pending = entry.get("pending_acquire") if isinstance(entry.get("pending_acquire"), dict) else {}
        return context, pending

    def save_lease(self, instance_id, host_epoch, context, pending):
        def change(data):
            leases = data.get("leases") if isinstance(data.get("leases"), dict) else {}
            if context or pending:
                leases[str(instance_id)] = {"host_epoch": host_epoch, "context": dict(context),
                                            "pending_acquire": dict(pending)}
            else:
                leases.pop(str(instance_id), None)
            data["leases"] = leases
        self.update(change)


class CliSession(core.BridgeSession):
    """A BridgeSession whose lease context and acquire nonces persist per client key and instance."""

    def __init__(self, instance_id=None, client_key=None):
        self.store = StateStore(client_key)
        self._lease_target = None
        super().__init__(instance_id, client_key=client_key)
        self.agent_name = "bab"
        self.agent_version = version()
        if not instance_id and self.auth_mode != "explicit_credential":
            selected = self.store.load().get("selected_instance_id")
            self.selected_instance_id = selected if isinstance(selected, str) and selected else None

    def record_or_discover(self):
        record = super().record_or_discover()
        target = (record.get("instance_id"), record.get("host_epoch"))
        if target != self._lease_target:
            self._lease_target = target
            context, pending = self.store.lease(*target)
            self._lease_context = context
            self._pending_acquire = pending
        return record

    def _lease_changed(self):
        if self._lease_target is not None:
            self.store.save_lease(*self._lease_target, self._lease_context, self._pending_acquire)

    def call(self, name, arguments, operation_key=None):
        """One tools/call; returns the MCP-shaped result dictionary."""
        if name in core.PROXY_TOOL_NAMES:
            payload, is_error = self.proxy_call(name, arguments)
            return {"structuredContent": payload, "isError": is_error}
        params = {"name": name, "arguments": arguments}
        if operation_key:
            params["_meta"] = {"blender_ai_bridge/operation_key": operation_key}
        return self.forward({"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": "tools/call", "params": params})

    def tools(self):
        result = self.forward({"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": "tools/list", "params": {}})
        tools = [tool for tool in result.get("tools") or [] if isinstance(tool, dict)]
        names = {tool.get("name") for tool in tools}
        return tools + [tool for tool in core.PROXY_TOOLS if tool["name"] not in names]


# ---------------------------------------------------------------- output shaping

def summary(description, limit=110):
    text = " ".join(str(description or "").split())
    match = re.match(r"(.+?[.!?])(\s|$)", text)
    first = match.group(1) if match else text
    return first if len(first) <= limit else first[: limit - 1].rstrip() + "…"


def _type_label(schema):
    if not isinstance(schema, dict):
        return "any"
    if "enum" in schema:
        return "|".join(json.dumps(value) for value in schema["enum"][:8])
    kind = schema.get("type")
    if isinstance(kind, list):
        return "|".join(map(str, kind))
    if kind == "array":
        return "array<" + _type_label(schema.get("items")) + ">"
    if kind:
        return str(kind)
    for key in ("oneOf", "anyOf"):
        if isinstance(schema.get(key), list):
            return "|".join(_type_label(item) for item in schema[key][:4])
    return "any"


def call_shape(tool):
    schema = tool.get("inputSchema") or {}
    properties = schema.get("properties") or {}
    required = [name for name in schema.get("required") or [] if name in properties]
    return ({name: _type_label(properties[name]) for name in required},
            {name: _type_label(value) for name, value in properties.items() if name not in required})


def read_only(tool):
    return bool((tool.get("annotations") or {}).get("readOnlyHint"))


def shape_result(result, raw=False, images_dir=None):
    """Drop the text copy of structuredContent and keep base64 images out of stdout."""
    if raw:
        return result
    structured = result.get("structuredContent")
    shaped = {"isError": bool(result.get("isError"))}
    texts, images, other = [], [], []
    for index, item in enumerate(result.get("content") or []):
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            text = item.get("text", "")
            try:
                if structured is not None and json.loads(text) == structured:
                    continue
            except ValueError:
                pass
            texts.append(text)
        elif kind == "image" and isinstance(item.get("data"), str):
            mime = str(item.get("mimeType") or "image/png")
            entry = {"index": index, "mimeType": mime, "bytes": len(item["data"]) * 3 // 4}  # index: what a tool's `content_index` names
            if images_dir is not None:
                images_dir.mkdir(parents=True, exist_ok=True)
                extension = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(mime, ".bin")
                path = images_dir / f"bab-{uuid.uuid4().hex[:12]}-{index}{extension}"
                path.write_bytes(base64.b64decode(item["data"]))
                entry["path"] = str(path)
            else:
                entry["omitted"] = "pass --images DIR to save it"
            images.append(entry)
        else:
            other.append(item)
    if structured is not None:
        shaped["result"] = structured
    if texts:
        shaped["text"] = texts[0] if len(texts) == 1 else texts
    if images:
        shaped["images"] = images
    if other:
        shaped["content"] = other
    return shaped


def emit(payload, compact=False):
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) if compact else json.dumps(payload, ensure_ascii=False, indent=2)
    stream = sys.stdout
    try:
        stream.write(text + "\n")
    except UnicodeEncodeError:
        stream.buffer.write((text + "\n").encode("utf-8"))
    stream.flush()


def parse_arguments(text, source):
    try:
        value = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        raise UsageError(f"{source} is not valid JSON: {exc}") from None
    if not isinstance(value, dict):
        raise UsageError(f"{source} must be a JSON object")
    return value


def read_text_source(path):
    if path == "-":
        return sys.stdin.read(), "stdin"
    try:
        return Path(path).read_text(encoding="utf-8-sig"), path
    except OSError as exc:
        raise UsageError(f"cannot read {path}: {exc}") from None


def find_tool(tools, name):
    for tool in tools:
        if tool.get("name") == name:
            return tool
    close = difflib.get_close_matches(name, [tool.get("name", "") for tool in tools], n=5, cutoff=0.5)
    hint = f"; did you mean: {', '.join(close)}" if close else "; `bab find <words>` searches descriptions"
    raise UsageError(f"unknown tool '{name}'{hint}")


def search(tools, words, limit):
    words = [word.lower() for word in words if word.strip()]
    rows = []
    for tool in tools:
        name = tool.get("name", "").lower()
        description = str(tool.get("description") or "").lower()
        params = " ".join((tool.get("inputSchema") or {}).get("properties") or {}).lower()
        hits = [5 * (word in name) + 2 * (word in description) + (word in params) for word in words]
        if words and all(hits):
            rows.append((-sum(hits), tool.get("name", ""), tool))
    rows.sort(key=lambda row: (row[0], row[1]))
    results = []
    for _, _, tool in rows[:limit]:
        required, optional = call_shape(tool)
        results.append({"name": tool["name"], "summary": summary(tool.get("description")),
                        "required": required, "optional": sorted(optional), "read_only": read_only(tool)})
    payload = {"query": " ".join(words), "matched": len(rows), "results": results}
    if len(rows) > limit:
        payload["truncated"] = True
        payload["note"] = f"{len(rows)} matches, showing {limit}: add words or raise --limit."
    return payload


# ---------------------------------------------------------------- commands

def tool_error_exit(result):
    return EXIT_TOOL_ERROR if result.get("isError") else EXIT_OK


def cmd_instances(session, options):
    payload, is_error = session.proxy_call("bridge_list_instances", {})
    payload["note"] = "`bab select <instance_id>` remembers one for this client key; `--instance` targets one per call."
    emit(payload, options.compact)
    return EXIT_TOOL_ERROR if is_error else EXIT_OK


def cmd_select(session, options):
    payload, is_error = session.proxy_call("bridge_select_instance", {"instance_id": options.instance_id})
    if not is_error:
        session.store.update(lambda data: data.__setitem__("selected_instance_id", options.instance_id))
        payload["note"] = "Later bab calls with this client key target this instance until `bab release`."
    emit(payload, options.compact)
    return EXIT_TOOL_ERROR if is_error else EXIT_OK


def cmd_release(session, options):
    previous = session.store.load().get("selected_instance_id")
    session.store.update(lambda data: data.pop("selected_instance_id", None))
    emit({"released_instance_id": previous, "selected_instance_id": None,
          "note": "Any write lease stays held until `bab lease release` or its TTL."}, options.compact)
    return EXIT_OK


def cmd_session(session, options):
    payload = {"client_key": session.client_key, "client_key_source": options.client_key_source,
               "state_file": str(session.store.path), "cli_version": version(),
               "selected_instance_id": session.selected_instance_id or session.pinned_instance_id}
    try:
        record = session.record_or_discover()
        payload.update({"instance_id": record.get("instance_id"), "scene_name": record.get("scene_name"),
                        "pinned_scene": session.pinned_scene or None,
                        "lease_held_locally": bool(session.lease_context)})
    except Exception as exc:
        payload["instance_error"] = str(exc)
    emit(payload, options.compact)
    return EXIT_OK


def cmd_tools(session, options):
    tools = session.tools()
    if options.text:
        width = max((len(tool.get("name", "")) for tool in tools), default=0)
        for tool in sorted(tools, key=lambda item: item.get("name", "")):
            print(f"{tool.get('name', ''):<{width}}  {summary(tool.get('description'))}")
        return EXIT_OK
    emit({"count": len(tools),
          "tools": {tool["name"]: summary(tool.get("description")) for tool in sorted(tools, key=lambda item: item.get("name", ""))},
          "note": "`bab help <tool> --brief` gives the call shape; `bab find <words>` searches."}, options.compact)
    return EXIT_OK


def cmd_find(session, options):
    emit(search(session.tools(), options.words, options.limit), options.compact)
    return EXIT_OK


def cmd_help(session, options):
    tool = find_tool(session.tools(), options.tool)
    required, optional = call_shape(tool)
    if options.brief:
        example = {name: f"<{kind}>" for name, kind in required.items()}
        emit({"tool": tool["name"], "required": required, "optional": optional, "read_only": read_only(tool),
              "example": f"bab call {tool['name']} '{json.dumps(example, ensure_ascii=False)}'"}, options.compact)
        return EXIT_OK
    payload = {"tool": tool["name"], "description": tool.get("description"), "required": required,
               "optional": optional, "inputSchema": tool.get("inputSchema"), "annotations": tool.get("annotations")}
    for key in ("outputSchema", "title"):
        if key in tool:
            payload[key] = tool[key]
    emit(payload, options.compact)
    return EXIT_OK


def _call_arguments(options):
    if options.args_file is not None and options.arguments is not None:
        raise UsageError("give the arguments inline or with --args-file, not both")
    if options.args_file is not None:
        text, source = read_text_source(options.args_file)
        return parse_arguments(text, source)
    return parse_arguments(options.arguments or "{}", "arguments")


def cmd_call(session, options):
    result = session.call(options.tool, _call_arguments(options), options.operation_key)
    emit(shape_result(result, options.raw, Path(options.images) if options.images else None), options.compact)
    return tool_error_exit(result)


def _batch_items(text, source):
    stripped = text.strip()
    if not stripped:
        return []
    try:
        items = json.loads(stripped) if stripped.startswith("[") else [json.loads(line) for line in stripped.splitlines() if line.strip()]
    except ValueError as exc:
        raise UsageError(f"{source}: expected a JSON array or JSON lines: {exc}") from None
    checked = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not isinstance(item.get("tool"), str):
            raise UsageError(f"{source}: item {index} needs {{\"tool\": name, \"arguments\": {{...}}}}")
        arguments = item.get("arguments", {})
        if not isinstance(arguments, dict):
            raise UsageError(f"{source}: item {index} arguments must be an object")
        checked.append((item["tool"], arguments, item.get("operation_key")))
    return checked


def cmd_batch(session, options):
    text, source = read_text_source(options.file)
    worst = EXIT_OK
    images = Path(options.images) if options.images else None
    for index, (tool, arguments, operation_key) in enumerate(_batch_items(text, source)):
        try:
            result = session.call(tool, arguments, operation_key)
            row = {"index": index, "tool": tool, **shape_result(result, options.raw, images)}
            code = tool_error_exit(result)
        except core.LeaseRequired as exc:
            row = {"index": index, "tool": tool, "isError": True, "error": f"{exc}: {LEASE_HINT}"}
            code = EXIT_LEASE
        except (core.RpcError, RuntimeError, OSError) as exc:
            row = {"index": index, "tool": tool, "isError": True, "error": str(exc)}
            code = EXIT_BRIDGE
        emit(row, compact=True)
        worst = max(worst, code)
        if code and not options.keep_going:
            break
    return worst


def cmd_pin(session, options):
    payload, is_error = session.proxy_call("bridge_pin_scene", {"scene_name": options.scene_name})
    emit(payload, options.compact)
    return EXIT_TOOL_ERROR if is_error else EXIT_OK


def cmd_unpin(session, options):
    payload, is_error = session.proxy_call("bridge_release_scene", {})
    emit(payload, options.compact)
    return EXIT_TOOL_ERROR if is_error else EXIT_OK


def cmd_status(session, options):
    payload, is_error = session.proxy_call("bridge_call_status", {"call_id": options.call_id})
    emit(payload, options.compact)
    return EXIT_TOOL_ERROR if is_error else EXIT_OK


def _data(result):
    structured = result.get("structuredContent")
    if isinstance(structured, dict) and isinstance(structured.get("data"), dict):
        return structured["data"]
    return structured if isinstance(structured, dict) else {}


def cmd_lease(session, options):
    if options.action == "acquire":
        observed = session.call("observe_write_context", {"scene_id": options.scene_id} if options.scene_id else {})
        target = _data(observed)
        if observed.get("isError") or not target.get("scene_id") or not target.get("revision"):
            emit(shape_result(observed), options.compact)
            return EXIT_TOOL_ERROR
        arguments = {"scene_id": target["scene_id"], "expected_revision": target["revision"]}
        if options.ttl is not None:
            arguments["ttl_seconds"] = options.ttl
        result = session.call("write_lease_acquire", arguments)
    elif options.action == "renew":
        result = session.call("write_lease_renew", {"ttl_seconds": options.ttl} if options.ttl is not None else {})
    elif options.action == "release":
        if not session.lease_context:
            session.record_or_discover()
        if not session.lease_context:
            emit({"released": False, "note": "this client key holds no lease on this instance"}, options.compact)
            return EXIT_OK
        result = session.call("write_lease_release", {})
    else:
        result = session.call("write_lease_status", {})
    shaped = shape_result(result)
    shaped["lease_held_locally"] = bool(session.lease_context)
    emit(shaped, options.compact)
    return tool_error_exit(result)


# ---------------------------------------------------------------- parser

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--instance", default=argparse.SUPPRESS, help="target this Blender instance id for this call")
    common.add_argument("--client-key", default=argparse.SUPPRESS,
                        help="stable client namespace (or BLENDER_AI_BRIDGE_CLIENT_KEY); default: a key saved once in the state folder")
    common.add_argument("--compact", action="store_true", default=argparse.SUPPRESS, help="one-line JSON")
    parser = argparse.ArgumentParser(prog="bab", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, parents=[common])
    parser.add_argument("--version", action="version", version=f"bab {version()}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(name, function, help_text):
        command = sub.add_parser(name, parents=[common], help=help_text, description=help_text)
        command.set_defaults(function=function)
        return command

    add("instances", cmd_instances, "list running Blender bridge instances")
    add("select", cmd_select, "remember one instance for this client key").add_argument("instance_id")
    add("release", cmd_release, "forget the remembered instance")
    add("session", cmd_session, "show client key, state file, target instance, scene pin and lease (no secrets)")
    tools = add("tools", cmd_tools, "list tools: name and one line")
    tools.add_argument("--text", action="store_true", help="plain 'name  summary' lines instead of JSON")
    find = add("find", cmd_find, "search tools by words in name, description and argument names")
    find.add_argument("words", nargs="+")
    find.add_argument("--limit", type=int, default=12)
    help_command = add("help", cmd_help, "full argument schema of one tool")
    help_command.add_argument("tool")
    help_command.add_argument("--brief", action="store_true", help="call shape only: required/optional argument types")
    call = add("call", cmd_call, "call one tool with JSON arguments")
    call.add_argument("tool")
    call.add_argument("arguments", nargs="?", help="JSON object (default {})")
    call.add_argument("--args-file", help="read the JSON arguments from a file, or - for stdin")
    call.add_argument("--operation-key", help="idempotency key forwarded as blender_ai_bridge/operation_key")
    call.add_argument("--raw", action="store_true", help="print the full MCP result unchanged")
    call.add_argument("--images", help="save returned images into this folder and print their paths")
    batch = add("batch", cmd_batch, "run calls from a JSON array or JSON lines of {tool, arguments} in one session")
    batch.add_argument("file", nargs="?", default="-", help="file, or - for stdin (default)")
    batch.add_argument("--keep-going", action="store_true", help="continue after a failed call")
    batch.add_argument("--raw", action="store_true")
    batch.add_argument("--images")
    add("pin", cmd_pin, "pin later calls of this client key to a scene (the window is not switched)").add_argument("scene_name")
    add("unpin", cmd_unpin, "clear the scene pin")
    add("status", cmd_status, "result of a timed-out call by call_id").add_argument("call_id")
    lease = add("lease", cmd_lease, "write lease: acquire | renew | release | status")
    lease.add_argument("action", choices=("acquire", "renew", "release", "status"))
    lease.add_argument("--scene-id", help="scene to lease (default: the current or pinned scene)")
    lease.add_argument("--ttl", type=float, help="lease time to live in seconds (1..3600, bridge default 120)")
    return parser


def main(argv=None):
    parser = build_parser()
    options = parser.parse_args(argv)
    options.instance = getattr(options, "instance", None)
    options.compact = getattr(options, "compact", False)
    try:
        client_key, options.client_key_source = resolve_client_key(getattr(options, "client_key", None))
        session = CliSession(options.instance, client_key=client_key)
        return options.function(session, options)
    except UsageError as exc:
        print(f"bab: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except core.LeaseRequired as exc:
        print(f"bab: {exc}: {LEASE_HINT}", file=sys.stderr)
        return EXIT_LEASE
    except ValueError as exc:
        print(f"bab: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except (core.RpcError, RuntimeError, OSError) as exc:
        print(f"bab: {exc}", file=sys.stderr)
        return EXIT_BRIDGE


if __name__ == "__main__":
    sys.exit(main())
