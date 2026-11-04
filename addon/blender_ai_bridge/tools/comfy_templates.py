# SPDX-License-Identifier: GPL-3.0-or-later
"""Built-in local ComfyUI workflow templates for standard checkpoint models.

The templates produce prompt-API graphs for common checkpoint txt2img/img2img
pipelines. They are submitted through the existing local ComfyUI job tools and do
not include model weights or a cloud service.
"""

from __future__ import annotations

from pathlib import Path

from . import comfy_bridge, comfy_jobs
from .contract import _error, _request, _result
from .vision_contract import envelope

TEMPLATES = {
    "checkpoint_txt2img": {
        "description": "Standard CheckpointLoaderSimple -> CLIPTextEncode x2 -> EmptyLatentImage -> KSampler -> VAEDecode -> SaveImage graph.",
        "required": ["checkpoint", "positive"],
        "optional": ["negative", "width", "height", "steps", "cfg", "seed", "sampler", "scheduler", "batch_size", "filename_prefix"],
    },
    "checkpoint_img2img": {
        "description": "Upload a local image, LoadImage -> VAEEncode -> KSampler -> VAEDecode -> SaveImage with a standard checkpoint graph.",
        "required": ["checkpoint", "positive", "image_path"],
        "optional": ["negative", "steps", "cfg", "seed", "sampler", "scheduler", "denoise", "filename_prefix"],
    },
}
DEFAULT_SAMPLER = "euler"
DEFAULT_SCHEDULER = "normal"
MAX_TEXT = 8000


def _text(params, key, default="", required=False):
    value = params.get(key, default)
    if value is None:
        value = default
    value = str(value)
    if required and not value.strip():
        raise ValueError(f"{key} is required")
    if len(value) > MAX_TEXT:
        raise ValueError(f"{key} must be at most {MAX_TEXT} characters")
    return value


def _int(params, key, default, minimum, maximum):
    value = params.get(key, default)
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be an integer")
    if value < minimum or value > maximum:
        raise ValueError(f"{key} must be between {minimum} and {maximum}")
    return value


def _float(params, key, default, minimum, maximum):
    value = params.get(key, default)
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a number")
    if value < minimum or value > maximum:
        raise ValueError(f"{key} must be between {minimum} and {maximum}")
    return value


def _base_params(params):
    checkpoint = _text(params, "checkpoint", required=True)
    positive = _text(params, "positive", required=True)
    negative = _text(params, "negative", "")
    steps = _int(params, "steps", 20, 1, 200)
    cfg = _float(params, "cfg", 7.0, 0.0, 30.0)
    seed = _int(params, "seed", -1, -1, 0xFFFFFFFF)
    sampler = _text(params, "sampler", DEFAULT_SAMPLER) or DEFAULT_SAMPLER
    scheduler = _text(params, "scheduler", DEFAULT_SCHEDULER) or DEFAULT_SCHEDULER
    filename_prefix = _text(params, "filename_prefix", "BlenderAI") or "BlenderAI"
    return {
        "checkpoint": checkpoint,
        "positive": positive,
        "negative": negative,
        "steps": steps,
        "cfg": cfg,
        "seed": seed,
        "sampler": sampler,
        "scheduler": scheduler,
        "filename_prefix": filename_prefix,
    }


def _txt2img(params):
    base = _base_params(params)
    width = _int(params, "width", 512, 64, 4096)
    height = _int(params, "height", 512, 64, 4096)
    batch_size = _int(params, "batch_size", 1, 1, 16)
    if width % 8 or height % 8:
        raise ValueError("width and height must be multiples of 8")
    workflow = {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "seed": base["seed"],
                "steps": base["steps"],
                "cfg": base["cfg"],
                "sampler_name": base["sampler"],
                "scheduler": base["scheduler"],
                "denoise": 1.0,
                "model": ["4", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["5", 0],
            },
        },
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": base["checkpoint"]}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": batch_size}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": base["positive"], "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": base["negative"], "clip": ["4", 1]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": base["filename_prefix"]}},
    }
    return workflow, {**base, "width": width, "height": height, "batch_size": batch_size}


def _img2img(params, image_name):
    base = _base_params(params)
    denoise = _float(params, "denoise", 0.6, 0.0, 1.0)
    workflow = {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "seed": base["seed"],
                "steps": base["steps"],
                "cfg": base["cfg"],
                "sampler_name": base["sampler"],
                "scheduler": base["scheduler"],
                "denoise": denoise,
                "model": ["4", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["10", 0],
            },
        },
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": base["checkpoint"]}},
        "5": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": base["positive"], "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": base["negative"], "clip": ["4", 1]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": base["filename_prefix"]}},
        "10": {"class_type": "VAEEncode", "inputs": {"pixels": ["5", 0], "vae": ["4", 2]}},
    }
    return workflow, {**base, "denoise": denoise, "image_name": image_name}


def list_comfy_templates():
    request_id = _request()
    templates = [{"name": name, **spec} for name, spec in sorted(TEMPLATES.items())]
    data = {
        "count": len(templates),
        "templates": templates,
        "base_url": comfy_bridge.BASE_URL,
        "local_only": True,
        "note": "Built-in prompt-API graphs for standard checkpoint models; model files, custom nodes and running ComfyUI remain user-provided.",
    }
    return _result(envelope(request_id, "complete", data, []))


def _rewrap(result, request_id):
    envelope_data = result.get("structuredContent") or {}
    error = (envelope_data.get("errors") or [{}])[0]
    return _error(
        error.get("code") or "CAPABILITY_UNAVAILABLE",
        error.get("reason") or "ComfyUI template submission failed",
        error.get("details") or {},
        request_id,
    )


def submit_comfy_template(template, params, client_id="", timeout_seconds=60):
    request_id = _request()
    template = str(template or "").strip()
    if template not in TEMPLATES:
        return _error("INVALID_INPUT", f"Unknown ComfyUI template: {template}", {"templates": sorted(TEMPLATES)}, request_id)
    if not isinstance(params, dict):
        return _error("INVALID_INPUT", "params must be an object", {}, request_id)
    try:
        if template == "checkpoint_txt2img":
            workflow, summary = _txt2img(params)
            uploaded = None
        else:
            image_path = Path(str(params.get("image_path") or "")).expanduser()
            if not image_path.is_file():
                raise ValueError("image_path must be an existing local image")
            try:
                image_name = comfy_bridge.upload_image(image_path)
            except Exception as exc:
                return _error(
                    "CAPABILITY_UNAVAILABLE",
                    f"Could not upload the img2img source to ComfyUI: {type(exc).__name__}: {exc}",
                    {"base_url": comfy_bridge.BASE_URL, "image_path": str(image_path)},
                    request_id,
                )
            workflow, summary = _img2img(params, image_name)
            uploaded = image_name
    except ValueError as exc:
        return _error("INVALID_INPUT", str(exc), {"template": template}, request_id)
    result = comfy_jobs.submit_comfy_workflow(workflow, client_id=client_id, timeout_seconds=timeout_seconds)
    if result.get("isError"):
        return _rewrap(result, request_id)
    submitted = (result.get("structuredContent") or {}).get("data") or {}
    data = {
        "template": template,
        "prompt_id": submitted.get("prompt_id"),
        "client_id": submitted.get("client_id"),
        "number": submitted.get("number"),
        "node_errors": submitted.get("node_errors") or {},
        "uploaded_image": uploaded,
        "parameters": summary,
        "workflow_nodes": {node_id: node["class_type"] for node_id, node in workflow.items()},
        "base_url": comfy_bridge.BASE_URL,
        "note": "Submitted to local ComfyUI with a built-in checkpoint graph; poll with get_comfy_job.",
    }
    return _result(envelope(request_id, "complete", data, []))


READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS = {
    "list_comfy_templates": {
        "fn": list_comfy_templates,
        "description": "List built-in local ComfyUI workflow templates (checkpoint txt2img/img2img) with required/optional parameters. Read-only.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": READ_ONLY,
    },
    "submit_comfy_template": {
        "fn": submit_comfy_template,
        "description": "Build and submit a built-in checkpoint ComfyUI workflow (txt2img or img2img) to the local server. Uploads an img2img source; returns a prompt_id for get_comfy_job.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "template": {"type": "string", "enum": sorted(TEMPLATES)},
                "params": {
                    "type": "object",
                    "properties": {
                        "checkpoint": {"type": "string", "minLength": 1},
                        "positive": {"type": "string", "minLength": 1},
                        "negative": {"type": "string", "default": ""},
                        "width": {"type": "integer", "minimum": 64, "maximum": 4096, "default": 512},
                        "height": {"type": "integer", "minimum": 64, "maximum": 4096, "default": 512},
                        "steps": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20},
                        "cfg": {"type": "number", "minimum": 0, "maximum": 30, "default": 7},
                        "seed": {"type": "integer", "minimum": -1, "maximum": 4294967295, "default": -1},
                        "sampler": {"type": "string", "default": DEFAULT_SAMPLER},
                        "scheduler": {"type": "string", "default": DEFAULT_SCHEDULER},
                        "batch_size": {"type": "integer", "minimum": 1, "maximum": 16, "default": 1},
                        "filename_prefix": {"type": "string", "default": "BlenderAI"},
                        "image_path": {"type": "string", "default": ""},
                        "denoise": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.6},
                    },
                    "additionalProperties": True,
                },
                "client_id": {"type": "string", "default": ""},
                "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 300, "default": 60},
            },
            "required": ["template", "params"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
}
