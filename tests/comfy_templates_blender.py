# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for built-in checkpoint ComfyUI templates (fake server)."""

import json
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge.tools import call_tool, comfy_bridge, vision  # noqa: E402

REQUESTS = []


class Handler(BaseHTTPRequestHandler):
    def _send(self, payload, status=200):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        if self.path == "/upload/image":
            REQUESTS.append({"path": self.path, "body": {"bytes": len(raw)}})
            self._send({"name": "uploaded.png", "subfolder": ""})
            return
        body = json.loads(raw or b"{}")
        REQUESTS.append({"path": self.path, "body": body})
        if self.path == "/prompt":
            self._send({"prompt_id": "p-template", "number": 7, "node_errors": {}})
        else:
            self._send({}, 404)

    def do_GET(self):
        if self.path == "/queue":
            self._send({"queue_running": [], "queue_pending": []})
        else:
            self._send({})

    def log_message(self, *_args):
        pass


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    directory = Path(tempfile.mkdtemp(prefix="bridge-comfy-templates-"))
    image_path = directory / "source.png"
    pixels = np.zeros((8, 8, 4), dtype=np.float32)
    pixels[:, :, 3] = 1.0
    vision._save_array_png(pixels, image_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    previous = comfy_bridge.BASE_URL
    comfy_bridge.BASE_URL = f"http://127.0.0.1:{server.server_port}"
    checks = {}
    try:
        list_result, listed = call("list_comfy_templates", {})
        templates = {item.get("name"): item for item in (listed.get("data") or {}).get("templates") or []}
        checks["list"] = (
            not list_result.get("isError")
            and (listed.get("data") or {}).get("count") == 2
            and set(templates) == {"checkpoint_txt2img", "checkpoint_img2img"}
            and "checkpoint" in templates.get("checkpoint_txt2img", {}).get("required", [])
            and "image_path" in templates.get("checkpoint_img2img", {}).get("required", [])
        )

        txt_result, txt = call(
            "submit_comfy_template",
            {
                "template": "checkpoint_txt2img",
                "params": {
                    "checkpoint": "model.safetensors",
                    "positive": "a character head",
                    "negative": "blurry",
                    "width": 640,
                    "height": 384,
                    "steps": 12,
                    "cfg": 5.5,
                    "seed": 42,
                    "sampler": "dpmpp_2m",
                    "scheduler": "karras",
                    "batch_size": 2,
                    "filename_prefix": "TemplateTest",
                },
                "client_id": "template-client",
            },
        )
        txt_data = txt.get("data") or {}
        posted = next((item["body"].get("prompt") for item in REQUESTS if item["path"] == "/prompt"), {})
        sampler = posted.get("3", {}).get("inputs", {})
        checks["txt2img"] = (
            not txt_result.get("isError")
            and txt_data.get("prompt_id") == "p-template"
            and txt_data.get("client_id") == "template-client"
            and posted.get("4", {}).get("class_type") == "CheckpointLoaderSimple"
            and posted["4"]["inputs"]["ckpt_name"] == "model.safetensors"
            and posted.get("5", {}).get("class_type") == "EmptyLatentImage"
            and posted["5"]["inputs"] == {"width": 640, "height": 384, "batch_size": 2}
            and posted.get("6", {}).get("inputs", {}).get("text") == "a character head"
            and posted.get("7", {}).get("inputs", {}).get("text") == "blurry"
            and sampler.get("seed") == 42
            and sampler.get("steps") == 12
            and sampler.get("cfg") == 5.5
            and sampler.get("sampler_name") == "dpmpp_2m"
            and sampler.get("scheduler") == "karras"
            and sampler.get("denoise") == 1.0
            and sampler.get("latent_image") == ["5", 0]
            and posted.get("9", {}).get("inputs", {}).get("filename_prefix") == "TemplateTest"
            and txt_data.get("uploaded_image") is None
        )

        REQUESTS.clear()
        img_result, img = call(
            "submit_comfy_template",
            {
                "template": "checkpoint_img2img",
                "params": {
                    "checkpoint": "model.safetensors",
                    "positive": "painted",
                    "image_path": str(image_path),
                    "denoise": 0.4,
                    "steps": 8,
                },
            },
        )
        img_data = img.get("data") or {}
        uploaded = [item for item in REQUESTS if item["path"] == "/upload/image"]
        posted = next((item["body"].get("prompt") for item in REQUESTS if item["path"] == "/prompt"), {})
        checks["img2img"] = (
            not img_result.get("isError")
            and img_data.get("prompt_id") == "p-template"
            and img_data.get("uploaded_image") == "uploaded.png"
            and len(uploaded) == 1
            and uploaded[0]["body"].get("bytes", 0) > 0
            and posted.get("5", {}).get("class_type") == "LoadImage"
            and posted["5"]["inputs"]["image"] == "uploaded.png"
            and posted.get("10", {}).get("class_type") == "VAEEncode"
            and posted["10"]["inputs"]["pixels"] == ["5", 0]
            and posted.get("3", {}).get("inputs", {}).get("latent_image") == ["10", 0]
            and posted["3"]["inputs"].get("denoise") == 0.4
            and "EmptyLatentImage" not in [node.get("class_type") for node in posted.values()]
        )

        missing_result, missing = call(
            "submit_comfy_template",
            {"template": "checkpoint_txt2img", "params": {"checkpoint": "model.safetensors"}},
        )
        checks["missing_positive"] = missing_result.get("isError") is True and code(missing) == "INVALID_INPUT"
        bad_size_result, bad_size = call(
            "submit_comfy_template",
            {"template": "checkpoint_txt2img", "params": {"checkpoint": "m", "positive": "p", "width": 100}},
        )
        checks["bad_size"] = bad_size_result.get("isError") is True and code(bad_size) == "INVALID_INPUT"
        missing_image_result, missing_image = call(
            "submit_comfy_template",
            {"template": "checkpoint_img2img", "params": {"checkpoint": "m", "positive": "p", "image_path": str(directory / "missing.png")}},
        )
        checks["missing_image"] = missing_image_result.get("isError") is True and code(missing_image) == "INVALID_INPUT"
        unknown_result, unknown = call(
            "submit_comfy_template",
            {"template": "unknown_template", "params": {"checkpoint": "m", "positive": "p"}},
        )
        checks["unknown_template"] = unknown_result.get("isError") is True and code(unknown) == "INVALID_INPUT"
    finally:
        comfy_bridge.BASE_URL = previous
        server.shutdown()
        server.server_close()
        shutil.rmtree(directory, ignore_errors=True)

    print(json.dumps({"checks": checks}, indent=2))
    print("COMFY_TEMPLATES_OK" if all(checks.values()) else "COMFY_TEMPLATES_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
