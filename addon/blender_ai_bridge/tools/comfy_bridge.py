# SPDX-License-Identifier: GPL-3.0-or-later
"""Local ComfyUI client and reviewed workflows for depth, normals and SAM3 masks."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import quote, urlsplit

BASE_URL = os.environ.get("BLENDER_BRIDGE_COMFY_URL", "http://127.0.0.1:8188").rstrip("/")
MOGE_MODEL = "moge_2_vitl_normal_fp16.safetensors"
SAM3_CHECKPOINT = "sam3.1_multiplex_fp16.safetensors"
OUTPUT_DIR = Path(tempfile.gettempdir()) / "blender_ai_bridge" / "comfy"
_INFO = {}
_PRINCIPAL_PROMPTS = {}


class ComfyError(RuntimeError):
    pass


def _connection(timeout):
    parts = urlsplit(BASE_URL)
    if parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost"}:
        raise ComfyError("ComfyUI must be a loopback HTTP endpoint")
    return http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)


def _owned_prompt_state():
    return OUTPUT_DIR / "owned-prompts.json"

def _prompt_journal():
    path=_owned_prompt_state()
    if not path.exists(): return {}
    value=json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value,dict): raise ComfyError("COMFY_OWNERSHIP_UNKNOWN")
    return value

def _track_prompt(identifier,state):
    from .candidate_store import atomic
    OUTPUT_DIR.mkdir(parents=True,exist_ok=True)
    value=_prompt_journal(); value[identifier]=state; atomic(_owned_prompt_state(),value)

def _json_request(method, path, payload=None, timeout=30):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    connection = _connection(timeout)
    attempt=uuid.uuid4().hex if method=="POST" and path=="/prompt" else None
    if attempt:
        from .. import client_context
        principal_id=client_context.owner_key()
        if len(_PRINCIPAL_PROMPTS)>=256:raise ComfyError('COMFY_PRINCIPAL_CAPACITY')
    if attempt: _track_prompt(attempt,"unknown")
    try:
        connection.request(method, path, body=body, headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        data = response.read()
        if response.status >= 400:
            raise ComfyError(f"ComfyUI HTTP {response.status}: {data[:500]!r}")
        result=json.loads(data) if data else {}
        if attempt:
            identifier=result.get("prompt_id")
            if identifier:
                _PRINCIPAL_PROMPTS[str(identifier)]=principal_id
                _track_prompt(str(identifier),"pending"); _track_prompt(attempt,"resolved")
            elif result.get("node_errors"):
                _track_prompt(attempt,"rejected")
        if method=="GET" and path.startswith("/history/") and isinstance(result,dict):
            for identifier,item in result.items():
                if isinstance(item,dict) and isinstance(item.get("status"),dict) and (item["status"].get("completed") or item["status"].get("status_str")=="error"):
                    _track_prompt(identifier,"terminal")
        return result
    finally:
        connection.close()


def object_info(name):
    if name in _INFO:
        return _INFO[name]
    data = _json_request("GET", f"/object_info/{quote(name)}", timeout=20)
    if name not in data:
        raise ComfyError(f"ComfyUI node '{name}' is not available")
    _INFO[name] = data[name]
    return _INFO[name]


def _combo_options(node, field):
    try:
        value = object_info(node)["input"]["required"][field]
        if isinstance(value, list):
            if len(value) > 1 and isinstance(value[1], dict) and value[1].get("options"):
                return value[1]["options"]
            if value and isinstance(value[0], list):
                return value[0]
            if value and all(isinstance(item, str) for item in value):
                return value
        return []
    except Exception:
        return []


def system_stats():
    return _json_request("GET", "/system_stats", timeout=2)


def _preflight(kinds):
    if "depth" in kinds or "normals" in kinds:
        for node in ("LoadImage", "LoadMoGeModel", "MoGeInference", "MoGeRender", "SaveImage"):
            object_info(node)
        if MOGE_MODEL not in _combo_options("LoadMoGeModel", "model_name"):
            raise ComfyError(f"{MOGE_MODEL} is not installed")
    if "segmentation" in kinds:
        for node in ("LoadImage", "CheckpointLoaderSimple", "CLIPTextEncode", "SAM3_Detect", "MaskToImage", "SaveImage"):
            object_info(node)
        if SAM3_CHECKPOINT not in _combo_options("CheckpointLoaderSimple", "ckpt_name"):
            raise ComfyError(f"{SAM3_CHECKPOINT} is not installed")


def upload_image(path):
    path = Path(path)
    if not path.is_file():
        raise ComfyError(f"Source image not found: {path}")
    boundary = "----BlenderAIBridge" + uuid.uuid4().hex
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    body = b"".join(
        [
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="image"; filename="{path.name}"\r\n'.encode(),
            f"Content-Type: {mime}\r\n\r\n".encode(),
            path.read_bytes(),
            f"\r\n--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n',
            f"--{boundary}--\r\n".encode(),
        ]
    )
    connection = _connection(60)
    try:
        connection.request(
            "POST",
            "/upload/image",
            body=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Content-Length": str(len(body))},
        )
        response = connection.getresponse()
        data = response.read()
        if response.status >= 400:
            raise ComfyError(f"ComfyUI upload HTTP {response.status}: {data[:500]!r}")
        result = json.loads(data)
        name = result.get("name") or path.name
        subfolder = result.get("subfolder") or ""
        return f"{subfolder}/{name}".lstrip("/") if subfolder else name
    finally:
        connection.close()


def _queue(graph):
    result = _json_request("POST", "/prompt", {"prompt": graph, "client_id": "blender-ai-bridge-" + uuid.uuid4().hex}, timeout=30)
    if result.get("node_errors"):
        raise ComfyError(f"ComfyUI rejected the workflow: {result['node_errors']}")
    prompt_id = result.get("prompt_id")
    if not prompt_id:
        raise ComfyError("ComfyUI returned no prompt_id")
    return prompt_id


def _wait(prompt_id, timeout=600):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = _json_request("GET", f"/history/{quote(prompt_id)}", timeout=15)
        entry = data.get(prompt_id)
        if entry:
            status = entry.get("status") or {}
            if status.get("status_str") == "error":
                raise ComfyError(f"ComfyUI job failed: {status.get('messages') or status}")
            if entry.get("outputs"):
                return entry
        time.sleep(0.5)
    raise ComfyError(f"ComfyUI job {prompt_id} did not finish within {timeout}s")


def _download(image, prompt_id, kind):
    filename = image.get("filename")
    if not filename:
        return None
    query = "&".join(
        f"{key}={quote(str(image.get(key, '')))}"
        for key in ("filename", "subfolder", "type")
        if image.get(key) is not None
    )
    connection = _connection(60)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    target = OUTPUT_DIR / f"{prompt_id[:8]}-{kind}-{Path(filename).name}"
    try:
        connection.request("GET", "/view?" + query)
        response = connection.getresponse()
        data = response.read()
        if response.status >= 400:
            raise ComfyError(f"ComfyUI view HTTP {response.status}")
        target.write_bytes(data)
        return {
            "kind": kind,
            "path": str(target),
            "filename": filename,
            "prompt_id": prompt_id,
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
        }
    finally:
        connection.close()


def _moge_graph(image_name, kinds, prefix, fov_x_degrees):
    graph = {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "2": {"class_type": "LoadMoGeModel", "inputs": {"model_name": MOGE_MODEL}},
        "3": {
            "class_type": "MoGeInference",
            "inputs": {
                "moge_model": ["2", 0],
                "image": ["1", 0],
                "resolution_level": 9,
                "fov_x_degrees": float(fov_x_degrees or 0.0),
                "batch_size": 1,
                "force_projection": True,
                "apply_mask": True,
                "refine_steps": 3,
            },
        },
    }
    node_map = {}
    next_id = 4
    for kind, output in (("depth", "depth"), ("normals", "normal_opengl")):
        if kind not in kinds:
            continue
        render_id = str(next_id)
        save_id = str(next_id + 1)
        next_id += 2
        graph[render_id] = {"class_type": "MoGeRender", "inputs": {"moge_geometry": ["3", 0], "output": output}}
        graph[save_id] = {
            "class_type": "SaveImage",
            "inputs": {"images": [render_id, 0], "filename_prefix": f"{prefix}/{kind}"},
        }
        node_map[save_id] = kind
    return graph, node_map


def _sam_graph(image_name, prompt, prefix):
    graph = {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "2": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": SAM3_CHECKPOINT}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 1]}},
        "4": {
            "class_type": "SAM3_Detect",
            "inputs": {
                "model": ["2", 0],
                "image": ["1", 0],
                "conditioning": ["3", 0],
                "threshold": 0.5,
                "refine_iterations": 2,
                "individual_masks": True,
            },
        },
        "5": {"class_type": "MaskToImage", "inputs": {"mask": ["4", 0]}},
        "6": {"class_type": "SaveImage", "inputs": {"images": ["5", 0], "filename_prefix": f"{prefix}/segmentation"}},
    }
    return graph, {"6": "segmentation"}


def analyze(image_path, kinds, segmentation_prompt="", fov_x_degrees=0.0, timeout=600):
    kinds = list(kinds)
    _preflight(kinds)
    image_name = upload_image(image_path)
    jobs = []
    images = []
    prefix = "blender-ai-bridge"
    moge_kinds = [kind for kind in kinds if kind in {"depth", "normals"}]
    if moge_kinds:
        graph, node_map = _moge_graph(image_name, moge_kinds, prefix, fov_x_degrees)
        prompt_id = _queue(graph)
        history = _wait(prompt_id, timeout=timeout)
        for node_id, output in (history.get("outputs") or {}).items():
            kind = node_map.get(node_id)
            if not kind:
                continue
            for image in output.get("images") or []:
                downloaded = _download(image, prompt_id, kind)
                if downloaded:
                    images.append(downloaded)
        jobs.append({"kind": "moge", "prompt_id": prompt_id})
    if "segmentation" in kinds:
        if not segmentation_prompt:
            raise ComfyError("segmentation requires known_metadata.segmentation_prompt")
        graph, node_map = _sam_graph(image_name, segmentation_prompt, prefix)
        prompt_id = _queue(graph)
        history = _wait(prompt_id, timeout=timeout)
        for node_id, output in (history.get("outputs") or {}).items():
            kind = node_map.get(node_id)
            if not kind:
                continue
            for image in output.get("images") or []:
                downloaded = _download(image, prompt_id, kind)
                if downloaded:
                    images.append(downloaded)
        jobs.append({"kind": "sam3", "prompt_id": prompt_id})
    if not images:
        raise ComfyError("ComfyUI completed but returned no images")
    return {"images": images, "jobs": jobs, "comfy_url": BASE_URL}
