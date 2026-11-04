# SPDX-License-Identifier: GPL-3.0-or-later
"""Full-document copy with explicit unsupported external dependencies."""
import shutil
from pathlib import Path
from .candidate_store import sha
import bpy


def dependencies(allow_file_images=False):
    refused = []
    for library in bpy.data.libraries:
        refused.append(
            {"kind": "linked_library", "name": library.name, "path": library.filepath}
        )
    for image in bpy.data.images:
        if image.type in {"RENDER_RESULT", "COMPOSITING"}:
            continue
        if image.is_dirty:
            raise ValueError(
                "UNSUPPORTED_DIRTY_IMAGE: unsaved pixel buffer " + image.name
            )
        if image.source in {"MOVIE", "SEQUENCE", "TILED"} or (
            image.source == "FILE"
            and not allow_file_images
            and not image.packed_file
            and not image.packed_files
        ):
            refused.append(
                {"kind": "unpacked_image", "name": image.name, "path": image.filepath}
            )
    for kind in ("movieclips", "sounds", "cache_files", "volumes"):
        for item in getattr(bpy.data, kind, ()):
            refused.append(
                {"kind": kind, "name": item.name, "path": getattr(item, "filepath", "")}
            )
    for font in bpy.data.fonts:
        if font.filepath not in {"", "<builtin>"} and not font.packed_file:
            refused.append({"kind": "font", "name": font.name, "path": font.filepath})
    for scene in bpy.data.scenes:
        if scene.sequence_editor and getattr(scene.sequence_editor, "strips", ()):
            refused.append({"kind": "sequencer", "name": scene.name})
    for obj in bpy.data.objects:
        for modifier in obj.modifiers:
            if modifier.type in {
                "MESH_CACHE",
                "MESH_SEQUENCE_CACHE",
                "FLUID",
                "CLOTH",
                "SOFT_BODY",
                "OCEAN",
            }:
                refused.append(
                    {"kind": "external_or_simulation_cache", "name": obj.name}
                )
        if obj.particle_systems:
            refused.append({"kind": "particle_cache", "name": obj.name})
    if refused:
        raise ValueError("UNSUPPORTED_DEPENDENCIES: " + str(refused[:20]))
    return {
        "version": 1,
        "external": [],
        "packed_images": [
            i.name for i in bpy.data.images if i.packed_file or i.packed_files
        ],
        "policy": "native local datablocks; no custom provider evaluation guarantee",
    }


def identity():
    paths = []
    for kind in (
        "images",
        "libraries",
        "fonts",
        "sounds",
        "movieclips",
        "cache_files",
        "volumes",
    ):
        for item in getattr(bpy.data, kind, ()):
            paths.append((kind, item.name, getattr(item, "filepath", None)))
    return {
        "filepath": bpy.data.filepath,
        "dirty": bool(bpy.data.is_dirty),
        "scene": bpy.context.scene.name,
        "paths": paths,
    }


def freeze_images(directory, limits, original_directory=None):
    """Freeze only bounded standard FILE images; never remap the live datablocks."""
    dependencies(allow_file_images=True)
    resources = Path(directory) / "resources"
    resources.mkdir(exist_ok=True)
    manifest = []
    total = 0
    for image in bpy.data.images:
        if image.source != "FILE" or image.packed_file or image.packed_files:
            continue
        if len(manifest) >= limits["max_image_files"]:
            raise ValueError("SNAPSHOT_LIMIT: image count")
        raw = image.filepath
        if raw.startswith("//") and original_directory:
            source = (Path(original_directory) / raw[2:]).resolve()
        else:
            source = Path(bpy.path.abspath(raw)).resolve()
        if not source.is_file():
            raise ValueError("UNSUPPORTED_DEPENDENCIES: missing image " + image.name)
        before = (source.stat().st_size, source.stat().st_mtime_ns, sha(source))
        total += before[0]
        if total > limits["max_image_bytes"]:
            raise ValueError("SNAPSHOT_LIMIT: image bytes")
        filename = str(len(manifest)).zfill(4) + source.suffix.lower()
        target = resources / filename
        with source.open("rb") as origin, target.open("xb") as output:
            shutil.copyfileobj(origin, output, 1024 * 1024)
        if (
            before != (source.stat().st_size, source.stat().st_mtime_ns, sha(source))
            or sha(target) != before[2]
        ):
            raise ValueError("SOURCE_DEPENDENCY_CHANGED: " + image.name)
        manifest.append(
            {
                "image": image.name,
                "file": "resources/" + filename,
                "sha256": before[2],
                "size_bytes": before[0],
            }
        )
    return {
        "version": 1,
        "artifact_kind": "full_scene_bundle",
        "images": manifest,
        "total_image_bytes": total,
    }


def pack_bundle(directory, manifest):
    """Remap only our private child, verify frozen bytes, then pack."""
    root = Path(directory).resolve()
    for item in manifest["images"]:
        path = (root / item["file"]).resolve()
        if root not in path.parents or sha(path) != item["sha256"]:
            raise ValueError("SNAPSHOT_DEPENDENCY_INTEGRITY_ERROR")
        image = bpy.data.images.get(item["image"])
        if image is None or image.source != "FILE":
            raise ValueError("SNAPSHOT_DEPENDENCY_IDENTITY_ERROR")
        image.filepath = str(path)
        image.reload()
        image.pack()
        if not image.packed_file and not image.packed_files:
            raise ValueError("SNAPSHOT_DEPENDENCY_PACK_FAILED")
    dependencies()


def live_copy(path, limits=None):
    for name in ("save_pre", "save_post", "save_post_fail"):
        if getattr(bpy.app.handlers, name, ()):
            raise ValueError("UNSUPPORTED_SAVE_HANDLER: " + name)
    from . import slot_config

    limits = limits or slot_config.read()
    manifest = freeze_images(path.parent, limits)
    before = identity()
    original = Path(before["filepath"]) if before["filepath"] else None
    digest = sha(original) if original and original.is_file() else None
    result = bpy.ops.wm.save_as_mainfile(
        filepath=str(path), copy=True, relative_remap=False, check_existing=False
    )
    if result != {"FINISHED"} or not path.is_file():
        raise ValueError("SNAPSHOT_CANCELLED")
    if identity() != before:
        raise ValueError(
            "SOURCE_INVARIANT_CHANGED: live filepath/dirty/scene/datablock paths"
        )
    if digest and sha(original) != digest:
        raise ValueError("SOURCE_INVARIANT_CHANGED: original bytes")
    return {
        "source": before,
        "original_sha256": digest,
        "snapshot_sha256": sha(path),
        "dependencies": manifest,
    }
