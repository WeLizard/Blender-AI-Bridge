"""CPU-only native refusal of unsaved image buffers before source copy effects."""

import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
import bpy
from blender_ai_bridge.tools import slot_snapshot

ROOT = Path(os.environ["S2_TEST_ROOT"])
checks = {}
for image in list(bpy.data.images):
    if image.type not in {"RENDER_RESULT", "COMPOSITING"}:
        bpy.data.images.remove(image)
for kind in ("FILE", "PACKED", "GENERATED"):
    image = bpy.data.images.new("Dirty-" + kind, width=2, height=2)
    if kind == "FILE":
        image.filepath_raw = str(ROOT / "source.png")
        image.file_format = "PNG"
        image.save()
        bpy.data.images.remove(image)
        image = bpy.data.images.load(str(ROOT / "source.png"))
    elif kind == "PACKED":
        image.pack()
    image.pixels[0] = 0.375
    image.update()
    checks[kind + "_is_actually_dirty"] = bool(image.is_dirty)
    before = (
        bpy.data.filepath,
        bool(bpy.data.is_dirty),
        image.filepath,
        bool(image.packed_file),
        list(image.pixels[:4]),
    )
    target = ROOT / (kind + "-copy.blend")
    try:
        slot_snapshot.live_copy(target)
        checks[kind + "_refused"] = False
    except ValueError as exc:
        checks[kind + "_refused"] = str(exc).startswith("UNSUPPORTED_DIRTY_IMAGE:")
    checks[kind + "_source_untouched"] = (
        before
        == (
            bpy.data.filepath,
            bool(bpy.data.is_dirty),
            image.filepath,
            bool(image.packed_file),
            list(image.pixels[:4]),
        )
        and not target.exists()
    )
    bpy.data.images.remove(image)
print("SLOT_DIRTY_IMAGE_NATIVE " + json.dumps(checks, sort_keys=True), flush=True)
assert all(checks.values()), checks
