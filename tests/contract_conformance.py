# SPDX-License-Identifier: GPL-3.0-or-later
"""R0 conformance audit: compare live tool schemas with tools_contract.json."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from jsonschema import Draft202012Validator

PROJECT = Path(__file__).resolve().parents[1]
BLENDER = Path(r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe")
HOLD = PROJECT / "tests" / "hold_blender.py"
DISCOVERY_DIR = Path(os.environ.get("BLENDER_AI_BRIDGE_DISCOVERY_DIR") or (Path.home() / ".blender-ai-bridge"))
PACKAGE = PROJECT / "docs" / "agent_eyes_package" / "Agent_Eyes_Blender_2026-10-21"
SPEC = PACKAGE / "specs" / "tools_contract.json"
OBSERVATION_SCHEMA = PACKAGE / "specs" / "observation.schema.json"
IGNORE = {"description", "$schema", "title"}


def canonical(value, key=""):
    if isinstance(value, dict):
        result = {}
        for name, item in value.items():
            if name in IGNORE:
                continue
            result[name] = canonical(item, name)
        return result
    if isinstance(value, list):
        items = [canonical(item, key) for item in value]
        if key in {"required", "enum"}:
            items = sorted(items, key=lambda item: json.dumps(item, sort_keys=True))
        return items
    return value


def schema_diff(expected, actual, path="", out=None):
    out = out if out is not None else []
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(set(expected) | set(actual)):
            child = f"{path}.{key}" if path else key
            if key not in expected:
                out.append({"path": child, "expected": "<absent>", "actual": actual[key]})
            elif key not in actual:
                out.append({"path": child, "expected": expected[key], "actual": "<absent>"})
            else:
                schema_diff(expected[key], actual[key], child, out)
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            out.append({"path": path, "expected": expected, "actual": actual})
            return out
        for index, (left, right) in enumerate(zip(expected, actual)):
            schema_diff(left, right, f"{path}[{index}]", out)
    elif expected != actual:
        out.append({"path": path, "expected": expected, "actual": actual})
    return out


def rpc(port, token, method, params=None, request_id=1, timeout=60):
    body = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/rpc",
        data=body,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    return json.loads(urllib.request.urlopen(request, timeout=timeout).read())


def tool_call(port, token, name, arguments, request_id):
    result = rpc(port, token, "tools/call", {"name": name, "arguments": arguments}, request_id)
    return result["result"]


def envelope(result):
    return result.get("structuredContent") or {}


def payload(result):
    return envelope(result).get("data") or {}


def error_code(result):
    env = envelope(result)
    errors = env.get("errors") or []
    return errors[0].get("code") if errors else env.get("code")


def resolve_pointer(document, pointer):
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        raise ValueError(f"Invalid JSON Pointer: {pointer!r}")
    current = document
    for raw in pointer[1:].split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(current, list):
            current = current[int(token)]
        elif isinstance(current, dict):
            current = current[token]
        else:
            raise KeyError(token)
    return current


def registry_errors(env, observation_schema):
    errors = []
    data = env.get("data") or {}
    cores = data.get("observations") or []
    registry = data.get("registry") or {}
    artifacts = registry.get("artifacts") or []
    transforms = registry.get("transforms") or []
    validator = Draft202012Validator(observation_schema)
    for core in cores:
        for error in validator.iter_errors(core):
            errors.append({"kind": "observation_schema", "path": list(error.path), "message": error.message})
    ids = set()
    for artifact in artifacts:
        missing = [key for key in ("artifact_id", "observation_id", "image_id", "role", "resource_pointer") if key not in artifact]
        if missing:
            errors.append({"kind": "artifact_fields", "missing": missing, "artifact": artifact})
            continue
        if artifact["artifact_id"] in ids:
            errors.append({"kind": "duplicate_artifact", "artifact_id": artifact["artifact_id"]})
        ids.add(artifact["artifact_id"])
        try:
            target = resolve_pointer(env, artifact["resource_pointer"])
        except Exception as exc:
            errors.append({"kind": "pointer", "artifact_id": artifact["artifact_id"], "error": str(exc)})
            continue
        if not isinstance(target, dict) or "uri" not in target or "sha256" not in target:
            errors.append({"kind": "pointer_target", "artifact_id": artifact["artifact_id"], "target": target})
        matching = [core for core in cores if core.get("observation_id") == artifact["observation_id"]]
        if not matching:
            errors.append({"kind": "artifact_observation", "artifact_id": artifact["artifact_id"]})
    roles = {(item.get("role"), item.get("image_id")) for item in artifacts}
    for core in cores:
        for image in core.get("images") or []:
            for role in ("source_image", "delivered_image"):
                if (role, image.get("image_id")) not in roles:
                    errors.append({"kind": "missing_image_artifact", "role": role, "image_id": image.get("image_id")})
        for index, channel in enumerate(core.get("channels") or []):
            for role, pointer in (
                ("channel_raw", f"/data/observations/{cores.index(core)}/channels/{index}/raw"),
                ("channel_preview", f"/data/observations/{cores.index(core)}/channels/{index}/preview/asset"),
            ):
                if (role, image_id_for(core)) not in roles and role not in {item.get("role") for item in artifacts}:
                    errors.append({"kind": "missing_channel_artifact", "role": role, "channel": channel.get("channel_id"), "pointer": pointer})
    for transform in transforms:
        missing = [
            key for key in (
                "transform_id", "observation_id", "image_id", "transform_pointer",
                "source_artifact_id", "delivered_artifact_id",
            ) if key not in transform
        ]
        if missing:
            errors.append({"kind": "transform_fields", "missing": missing, "transform": transform})
            continue
        try:
            target = resolve_pointer(env, transform["transform_pointer"])
        except Exception as exc:
            errors.append({"kind": "transform_pointer", "transform_id": transform["transform_id"], "error": str(exc)})
            continue
        if not isinstance(target, dict) or "source_to_delivered" not in target:
            errors.append({"kind": "transform_target", "transform_id": transform["transform_id"]})
        for key in ("source_artifact_id", "delivered_artifact_id"):
            if transform[key] not in ids:
                errors.append({"kind": "transform_binding", "transform_id": transform["transform_id"], "missing": transform[key]})
    return errors


def image_id_for(core):
    return (core.get("images") or [{}])[0].get("image_id")


def start_bridge():
    process = subprocess.Popen(
        [str(BLENDER), "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1", "--python", str(HOLD)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        line = process.stdout.readline()
        if not line:
            continue
        if "BRIDGE_READY" in line:
            parts = line.strip().split()
            instance, port = parts[1], int(parts[2])
            record_path = DISCOVERY_DIR / f"{process.pid}.json"
            for _ in range(100):
                if record_path.is_file():
                    record = json.loads(record_path.read_text(encoding="utf-8"))
                    return process, instance, port, record["token"]
                time.sleep(0.02)
            raise RuntimeError("Bridge discovery record was not written")
    process.kill()
    raise RuntimeError("Blender bridge did not start")


def main():
    spec = json.loads(SPEC.read_text(encoding="utf-8"))
    observation_schema = json.loads(OBSERVATION_SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(observation_schema)
    expected = {tool["name"]: tool["inputSchema"] for tool in spec["tools"]}

    process = None
    try:
        process, instance, port, token = start_bridge()
        listed = rpc(port, token, "tools/list")["result"]["tools"]
        actual = {tool["name"]: tool.get("inputSchema") or {} for tool in listed}

        report = {
            "spec": str(SPEC),
            "observation_schema": str(OBSERVATION_SCHEMA),
            "instance": instance,
            "tool_count": len(listed),
            "contract_tools": len(expected),
            "missing": sorted(set(expected) - set(actual)),
            "invalid_schemas": [],
            "mismatches": {},
        }
        for name in sorted(expected):
            if name not in actual:
                continue
            for label, schema in (("expected", expected[name]), ("actual", actual[name])):
                try:
                    Draft202012Validator.check_schema(schema)
                except Exception as exc:
                    report["invalid_schemas"].append({"tool": name, "side": label, "error": str(exc)})
            differences = schema_diff(canonical(expected[name]), canonical(actual[name]))
            if differences:
                report["mismatches"][name] = differences
        report["mismatch_count"] = sum(len(items) for items in report["mismatches"].values())

        checks = {}
        codes = {}
        try:
            delivery = {"image_delivery": "inline_image", "numeric_delivery": "inline_small_result"}
            view = {
                "kind": "diagnostic",
                "projection": "perspective",
                "resolution": {"width": 320, "height": 240},
            }
            setup = (
                "import bpy\n"
                "bpy.ops.object.select_all(action='SELECT')\n"
                "bpy.ops.object.delete(use_global=False)\n"
                "bpy.ops.mesh.primitive_cube_add(size=0.5, location=(0, 0, 0.25))\n"
                "cube = bpy.context.active_object\n"
                "cube.name = 'ConformanceCube'\n"
                "bpy.ops.object.camera_add(location=(3, -3, 2.4))\n"
                "bpy.context.active_object.name = 'ConformanceCamera'\n"
                "bpy.context.scene.camera = bpy.context.active_object\n"
                "result = {'cube': cube.name}\n"
            )
            setup_result = tool_call(port, token, "execute_bpy_script", {"code": setup}, 100)
            checks["setup"] = setup_result.get("isError") is False

            caps = tool_call(port, token, "get_capabilities", {"session_id": "conformance"}, 101)
            caps_data = payload(caps)
            checks["capabilities_fields"] = all(
                key in caps_data for key in ("session", "channels", "modes", "delivery", "coordinates", "limits")
            )
            checks["capabilities_session"] = (caps_data.get("session") or {}).get("session_id") == "conformance"

            base_args = {
                "session_id": "conformance",
                "view": view,
                "channels": ["rgb"],
                "consistency": "live_revision_guarded",
                "allow_partial": True,
                "delivery": delivery,
                "scope": {"object_ids": ["ConformanceCube"]},
            }
            observed = tool_call(port, token, "observe_scene", base_args, 102)
            obs_env = envelope(observed)
            obs_data = payload(observed)
            observation_id = obs_data.get("observation_id")
            artifact_id = "artifact-%s-source" % observation_id
            checks["observe_complete"] = obs_env.get("status") in {"complete", "partial"}
            checks["observation_schema"] = bool(observation_id) and not [
                error for error in registry_errors(obs_env, observation_schema) if error["kind"] == "observation_schema"
            ]
            registry_problems = registry_errors(obs_env, observation_schema)
            checks["registry_pointers"] = not registry_problems
            report["registry_problems"] = registry_problems[:20]
            checks["image_delivery"] = any(
                part.get("type") == "image" and part.get("data")
                for part in observed.get("content") or []
            )

            missing_caps = tool_call(port, token, "get_capabilities", {}, 103)
            codes["missing_session_id"] = error_code(missing_caps)

            unknown = tool_call(
                port, token, "observe_scene", {**base_args, "session_id": "missing-session"}, 104
            )
            codes["unknown_session"] = error_code(unknown)

            crop_oob = tool_call(
                port,
                token,
                "crop_observation",
                {
                    "observation_id": observation_id,
                    "source_image_artifact_id": artifact_id,
                    "rectangle": {"x": 300, "y": 200, "width": 100, "height": 100},
                    "coordinate_space": "source_pixels",
                    "resampling": "none",
                    "delivery": delivery,
                },
                105,
            )
            codes["crop_out_of_bounds"] = error_code(crop_oob)

            pick_oob = tool_call(
                port,
                token,
                "pick_surface",
                {
                    "observation": {"observation_id": observation_id, "access_mode": "live_if_unchanged"},
                    "image_artifact_id": artifact_id,
                    "pixel": {"x": 320, "y": 120, "coordinate_space": "source_pixels"},
                    "layer_policy": "first_visible",
                    "include_uv_overlap_impact": True,
                },
                106,
            )
            codes["pick_out_of_bounds"] = error_code(pick_oob)

            inspect_missing = tool_call(
                port,
                token,
                "inspect_object",
                {
                    "observation": {"observation_id": observation_id, "access_mode": "live_if_unchanged"},
                    "object_id": "DoesNotExist",
                    "fields": ["geometry"],
                    "geometry_state": "both",
                },
                107,
            )
            codes["object_not_found"] = error_code(inspect_missing)

            second = tool_call(
                port,
                token,
                "observe_scene",
                {
                    **base_args,
                    "view": {
                        "kind": "diagnostic",
                        "projection": "perspective",
                        "resolution": {"width": 256, "height": 192},
                    },
                },
                108,
            )
            second_id = payload(second).get("observation_id")
            criterion = [
                {
                    "criterion_id": "c1",
                    "statement": "The subject is visible.",
                    "required_evidence": ["observation"],
                    "requirement_source": "conformance",
                    "tolerance_spec_id": None,
                }
            ]
            incomparable = tool_call(
                port,
                token,
                "compare_observations",
                {
                    "before_observation_id": observation_id,
                    "after_observation_id": second_id,
                    "target_scope": {"object_ids": ["ConformanceCube"]},
                    "channels": ["rgb"],
                    "alignment": "same_view_required",
                    "allowed_changes": ["none"],
                    "protected_properties": [],
                    "task_criteria": criterion,
                },
                109,
            )
            codes["incomparable"] = error_code(incomparable)

            bad_artifact = tool_call(
                port,
                token,
                "analyze_reference",
                {
                    "image_artifact_id": "artifact-doesnotexist-source",
                    "analyses": ["depth"],
                    "model_ids": ["moge"],
                    "requested_use": "visual_hypothesis",
                    "delivery": delivery,
                },
                110,
            )
            codes["artifact_unavailable"] = error_code(bad_artifact)

            unavailable = tool_call(
                port,
                token,
                "analyze_reference",
                {
                    "image_artifact_id": artifact_id,
                    "analyses": ["intrinsics"],
                    "model_ids": ["moge"],
                    "requested_use": "visual_hypothesis",
                    "delivery": delivery,
                },
                111,
            )
            codes["model_unavailable"] = error_code(unavailable)

            moved = tool_call(
                port,
                token,
                "execute_bpy_script",
                {"code": "import bpy\nbpy.data.objects['ConformanceCube'].location.x += 0.1\nresult = {'moved': True}\n"},
                112,
            )
            stale = tool_call(
                port,
                token,
                "pick_surface",
                {
                    "observation": {"observation_id": observation_id, "access_mode": "live_if_unchanged"},
                    "image_artifact_id": artifact_id,
                    "pixel": {"x": 160, "y": 120, "coordinate_space": "source_pixels"},
                    "layer_policy": "first_visible",
                    "include_uv_overlap_impact": True,
                },
                113,
            )
            codes["stale_observation"] = error_code(stale)
        except Exception as exc:
            report["live_error"] = "%s: %s" % (type(exc).__name__, exc)

        expected_codes = {
            "missing_session_id": "INVALID_INPUT",
            "unknown_session": "SESSION_NOT_FOUND",
            "crop_out_of_bounds": "OUT_OF_BOUNDS",
            "pick_out_of_bounds": "OUT_OF_BOUNDS",
            "object_not_found": "OBJECT_NOT_FOUND",
            "incomparable": "INCOMPARABLE_OBSERVATIONS",
            "artifact_unavailable": "ARTIFACT_UNAVAILABLE",
            "model_unavailable": "MODEL_UNAVAILABLE",
            "stale_observation": "STALE_OBSERVATION",
        }
        checks.update({("code_%s" % name): codes.get(name) == expected for name, expected in expected_codes.items()})
        report["checks"] = checks
        report["negative_codes"] = codes
        report["negative_results"] = {
            "pick_out_of_bounds": {
                "status": envelope(pick_oob).get("status") if "pick_oob" in locals() else None,
                "errors": envelope(pick_oob).get("errors") if "pick_oob" in locals() else None,
            },
            "stale_observation": {
                "status": envelope(stale).get("status") if "stale" in locals() else None,
                "errors": envelope(stale).get("errors") if "stale" in locals() else None,
                "moved": moved.get("isError") if "moved" in locals() else None,
                "moved_result": (moved.get("structuredContent") or {}).get("result") if "moved" in locals() else None,
                "moved_modified": (moved.get("structuredContent") or {}).get("objects_modified") if "moved" in locals() else None,
                "observation_revision": payload(stale).get("observation_revision") if "stale" in locals() else None,
                "current_revision": payload(stale).get("current_revision") if "stale" in locals() else None,
                "stale_flag": payload(stale).get("stale") if "stale" in locals() else None,
            },
        }
        report["failures"] = sorted(name for name, passed in checks.items() if not passed)
        report["ok"] = (
            not report["missing"]
            and not report["invalid_schemas"]
            and not report["mismatches"]
            and not report["failures"]
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print("CONFORMANCE_OK" if report["ok"] else "CONFORMANCE_FAIL")
        return 0 if report["ok"] else 1
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
            record = DISCOVERY_DIR / f"{process.pid}.json"
            record.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
