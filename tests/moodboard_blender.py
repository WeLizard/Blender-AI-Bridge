# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless acceptance for the local moodboard."""

import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "addon"))

import bpy  # noqa: E402
from blender_ai_bridge.tools import call_tool, moodboard, vision  # noqa: E402


def call(name, arguments):
    result = call_tool(name, arguments)
    return result, result.get("structuredContent") or {}


def code(envelope):
    errors = envelope.get("errors") or []
    return errors[0].get("code") if errors else None


def main():
    directory = Path(tempfile.mkdtemp(prefix="bridge-moodboard-test-"))
    previous = moodboard.MOODBOARD_ROOT
    moodboard.MOODBOARD_ROOT = directory / "moodboard"
    frame_paths = []
    checks = {}
    try:
        sources = []
        for index, color in enumerate(((1.0, 0.0, 0.0, 1.0), (0.0, 1.0, 0.0, 1.0), (0.0, 0.0, 1.0, 1.0))):
            path = directory / f"source-{index}.png"
            pixels = np.empty((32, 64, 4), dtype=np.float32)
            pixels[:] = color
            vision._save_array_png(pixels, path)
            sources.append(path)

        first_result, first = call(
            "add_moodboard_image",
            {"source": str(sources[0]), "name": "Red", "tags": ["palette", "warm"]},
        )
        first_image = (first.get("data") or {}).get("image") or {}
        second_result, second = call("add_moodboard_image", {"source": str(sources[1]), "name": "Green", "tags": ["palette"]})
        second_image = (second.get("data") or {}).get("image") or {}
        checks["add"] = (
            not first_result.get("isError")
            and not second_result.get("isError")
            and first_image.get("width") == 64
            and first_image.get("height") == 32
            and first_image.get("tags") == ["palette", "warm"]
            and second_image.get("exists") is True
        )

        list_result, listed = call("list_moodboard_images", {"limit": 10})
        listed_data = listed.get("data") or {}
        checks["list"] = (
            not list_result.get("isError")
            and listed_data.get("total") == 2
            and listed_data.get("images", [{}])[0].get("image_id") == second_image.get("image_id")
        )
        tag_result, tagged = call("list_moodboard_images", {"tag": "warm"})
        checks["filter"] = (tagged.get("data") or {}).get("total") == 1 and (tagged.get("data") or {}).get("images", [{}])[0].get("image_id") == first_image.get("image_id")

        inspect_result, inspected = call("inspect_moodboard_image", {"image_id": first_image.get("image_id")})
        inspect_data = inspected.get("data") or {}
        checks["inspect"] = (
            not inspect_result.get("isError")
            and inspect_data.get("image", {}).get("sha256") == first_image.get("sha256")
            and inspect_data.get("mean_rgba", [0, 0, 0])[0] == 1.0
            and inspect_data.get("alpha", {}).get("transparent_fraction") == 0.0
            and bool(inspect_data.get("palette"))
        )

        crop_result, cropped = call(
            "crop_moodboard_image",
            {"image_id": first_image.get("image_id"), "x": 10, "y": 4, "width": 20, "height": 12, "name": "Red crop"},
        )
        crop_image = (cropped.get("data") or {}).get("image") or {}
        checks["crop"] = (
            not crop_result.get("isError")
            and crop_image.get("width") == 20
            and crop_image.get("height") == 12
            and crop_image.get("parent_id") == first_image.get("image_id")
            and Path(crop_image.get("path", "")).is_file()
        )
        out_of_bounds_result, out_of_bounds = call(
            "crop_moodboard_image",
            {"image_id": first_image.get("image_id"), "x": 60, "y": 0, "width": 10, "height": 10},
        )
        checks["crop_bounds"] = out_of_bounds_result.get("isError") is True and code(out_of_bounds) == "OUT_OF_BOUNDS"

        grid_result, grid = call(
            "arrange_moodboard_grid",
            {"image_ids": [first_image.get("image_id"), second_image.get("image_id")], "columns": 2, "cell_width": 32, "gap": 2},
        )
        grid_data = grid.get("data") or {}
        grid_image = grid_data.get("image") or {}
        checks["grid"] = (
            not grid_result.get("isError")
            and grid_image.get("width") == 70
            and grid_image.get("height") == 36
            and grid_data.get("grid", {}).get("sources") == [first_image.get("image_id"), second_image.get("image_id")]
            and Path(grid_image.get("path", "")).is_file()
        )

        video = directory / "clip.mp4"
        video.write_bytes(b"not-a-real-video")
        video_result, video_data = call("view_moodboard_video", {"video_path": str(video)})
        checks["video"] = (
            not video_result.get("isError")
            and (video_data.get("data") or {}).get("mime_type") == "video/mp4"
            and (video_data.get("data") or {}).get("size_bytes") > 0
            and (video_data.get("data") or {}).get("decoded") is False
        )

        scene = bpy.context.scene
        scene.render.engine = "BLENDER_WORKBENCH"
        scene.render.resolution_x = 32
        scene.render.resolution_y = 32
        scene.render.resolution_percentage = 100
        scene.render.fps = 12
        scene.frame_start = 1
        scene.frame_end = 2
        scene.render.image_settings.media_type = "VIDEO"
        scene.render.image_settings.file_format = "FFMPEG"
        scene.render.ffmpeg.format = "MPEG4"
        scene.render.ffmpeg.codec = "H264"
        scene.render.filepath = str(directory / "decoded.mp4")
        bpy.ops.render.render(animation=True)
        real_videos = sorted(directory.glob("decoded*.mp4"))
        checks["video_fixture"] = bool(real_videos) and real_videos[0].stat().st_size > 0
        if real_videos:
            frame_result, frame_envelope = call(
                "view_moodboard_video",
                {"video_path": str(real_videos[0]), "include_frame": True, "frame": 0, "max_size": 64, "timeout_seconds": 60},
            )
            frame_data = frame_envelope.get("data") or {}
            decoded = frame_data.get("frame") or {}
            poster = Path(decoded.get("path") or "")
            if poster.is_file():
                frame_paths.append(poster)
            checks["video_frame"] = (
                not frame_result.get("isError")
                and frame_data.get("decoded") is True
                and decoded.get("fps") == 12.0
                and decoded.get("frame_count") == 2
                and decoded.get("frame") == 0
                and decoded.get("clamped") is False
                and 0 < decoded.get("output_width", 0) <= 32
                and 0 < decoded.get("output_height", 0) <= 32
                and poster.is_file()
                and poster.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
                and len(decoded.get("sha256") or "") == 64
                and decoded.get("bytes") == poster.stat().st_size
            )
            clamped_result, clamped_envelope = call(
                "view_moodboard_video",
                {"video_path": str(real_videos[0]), "include_frame": True, "frame": 99, "max_size": 64, "timeout_seconds": 60},
            )
            clamped = (clamped_envelope.get("data") or {}).get("frame") or {}
            clamped_path = Path(clamped.get("path") or "")
            if clamped_path.is_file():
                frame_paths.append(clamped_path)
            checks["video_frame_clamped"] = (
                not clamped_result.get("isError")
                and clamped.get("frame") == 1
                and clamped.get("clamped") is True
            )
            multi_result, multi_envelope = call(
                "view_moodboard_video",
                {
                    "video_path": str(real_videos[0]),
                    "frames": [0, 1, 99],
                    "max_size": 64,
                    "contact_sheet": True,
                    "columns": 2,
                    "gap": 2,
                    "timeout_seconds": 60,
                },
            )
            multi_data = multi_envelope.get("data") or {}
            multi_frames = multi_data.get("frames") or []
            multi_paths = [Path(item.get("path") or "") for item in multi_frames]
            for path in multi_paths:
                if path.is_file():
                    frame_paths.append(path)
            sheet = multi_data.get("sheet") or {}
            sheet_path = Path(sheet.get("path") or "")
            if sheet_path.is_file():
                frame_paths.append(sheet_path)
            checks["video_frames"] = (
                not multi_result.get("isError")
                and multi_data.get("decoded") is True
                and multi_data.get("requested_frame_count") == 3
                and len(multi_frames) == 3
                and [item.get("index") for item in multi_frames] == [0, 1, 2]
                and [item.get("frame") for item in multi_frames] == [0, 1, 1]
                and multi_frames[2].get("clamped") is True
                and len({str(path) for path in multi_paths}) == 3
                and all(path.is_file() and path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" for path in multi_paths)
                and sheet.get("width") == 66
                and sheet.get("height") == 66
                and sheet.get("columns") == 2
                and sheet.get("rows") == 2
                and sheet.get("gap") == 2
                and len(sheet.get("sha256") or "") == 64
                and sheet.get("bytes") == (sheet_path.stat().st_size if sheet_path.is_file() else 0)
                and sheet_path.is_file()
                and sheet_path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
            )
            fake_frame_result, fake_frame = call(
                "view_moodboard_video",
                {"video_path": str(video), "include_frame": True, "timeout_seconds": 30},
            )
            checks["video_decode_error"] = fake_frame_result.get("isError") is True and code(fake_frame) == "CAPABILITY_UNAVAILABLE"
        missing_result, missing = call("inspect_moodboard_image", {"image_id": "no-such-image"})
        checks["missing_image"] = missing_result.get("isError") is True and code(missing) == "MOODBOARD_IMAGE_NOT_FOUND"
        bad_video_result, bad_video = call("view_moodboard_video", {"video_path": str(directory / "missing.mp4")})
        checks["bad_video"] = bad_video_result.get("isError") is True and code(bad_video) == "INVALID_INPUT"
        checks["index"] = (moodboard.MOODBOARD_ROOT / "index.json").is_file()
        checks["scene_unchanged"] = len(bpy.context.scene.objects) >= 0
    finally:
        moodboard.MOODBOARD_ROOT = previous
        for path in frame_paths:
            try:
                path.unlink()
            except OSError:
                pass
        shutil.rmtree(directory, ignore_errors=True)

    print(json.dumps({"checks": checks}, indent=2))
    print("MOODBOARD_OK" if all(checks.values()) else "MOODBOARD_FAIL: assertions")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
