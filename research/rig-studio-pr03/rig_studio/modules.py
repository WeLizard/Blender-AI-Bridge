"""Versioned, host-independent Rig Studio module graphs.

These records describe construction. They are not evidence that a Rigify rig
or skinned mesh has been generated. Legacy module rows remain opaque.
"""
from collections import Counter
import copy
import uuid

from . import core

RECORD_TYPE = "rs.module"
VERSION = 1
TEMPLATES = ("human", "biped_animal", "synthetic_six_limb")

# input type, output port -> (accepted input type, maximum children or None),
# required landmark slots, config schema. Port names are semantic, never bone names.
SPECS = {
    "root": (None, {"pelvis": ("pelvis_in", 1), "chain": ("chain_in", None),
                    "pivot": ("pivot_in", None)}, (), {}),
    "pelvis": ("pelvis_in", {"spine": ("spine_in", 1), "leg": ("leg_in", None),
                            "chain": ("chain_in", None), "pivot": ("pivot_in", None)},
               ("pelvis",), {}),
    "spine": ("spine_in", {"spine": ("spine_in", 1), "neck": ("neck_in", 1),
                          "clavicle": ("clavicle_in", None), "arm": ("arm_in", None),
                          "chain": ("chain_in", None),
                          "pivot": ("pivot_in", None)},
              ("base", "tip"), {"segments": (int, 1, 16)}),
    "neck": ("neck_in", {"head": ("head_in", 1), "chain": ("chain_in", None),
                        "pivot": ("pivot_in", None)},
             ("base", "tip"), {"segments": (int, 1, 8)}),
    "head": ("head_in", {"look": ("look_in", None), "chain": ("chain_in", None),
                        "pivot": ("pivot_in", None)}, ("head",), {}),
    "clavicle": ("clavicle_in", {"arm": ("arm_in", 1),
                                  "chain": ("chain_in", None), "pivot": ("pivot_in", None)},
                 ("base", "shoulder"), {}),
    "arm": ("arm_in", {"hand": ("hand_in", 1), "chain": ("chain_in", None),
                      "pivot": ("pivot_in", None)},
            ("shoulder", "elbow", "wrist"),
            {"ik_fk": bool, "twist_segments": (int, 0, 16)}),
    "leg": ("leg_in", {"chain": ("chain_in", None), "pivot": ("pivot_in", None)},
            ("hip", "knee", "ankle", "toe"),
            {"ik_fk": bool, "stance": ("plantigrade", "digitigrade")}),
    "hand": ("hand_in", {"chain": ("chain_in", None), "pivot": ("pivot_in", None)},
             ("wrist",), {"digits": (int, 0, 10), "phalanges": (int, 1, 5)}),
    "fk_chain": ("chain_in", {"chain": ("chain_in", None), "pivot": ("pivot_in", None)},
                 ("base", "tip"), {"segments": (int, 1, 64)}),
    "bend_chain": ("chain_in", {"chain": ("chain_in", None), "pivot": ("pivot_in", None)},
                   ("base", "tip"), {"segments": (int, 1, 64)}),
    "pivot": ("pivot_in", {"chain": ("chain_in", None), "pivot": ("pivot_in", None),
                          "look": ("look_in", None)}, ("pivot",), {}),
    "look": ("look_in", {}, ("origin", "target"), {}),
}

_ROLE_SLOTS = {
    ("pelvis", "pelvis"): "pelvis",
    ("spine", "base"): "pelvis",
    ("spine", "tip"): "neck",
    ("neck", "base"): "neck",
    ("neck", "tip"): "head",
    ("head", "head"): "head",
    ("clavicle", "shoulder"): "shoulder",
    ("arm", "shoulder"): "shoulder",
    ("arm", "elbow"): "elbow",
    ("arm", "wrist"): "wrist",
    ("hand", "wrist"): "wrist",
    ("leg", "hip"): "hip",
    ("leg", "knee"): "knee",
    ("leg", "ankle"): "ankle",
}


def _role_conflict(row, slot, point):
    """Check only explicit humanoid roles; custom limbs use unroled points."""
    role = point.get("role")
    if role is None:
        return False
    kind, side = row["module_type"], row["side"]
    expected = _ROLE_SLOTS.get((kind, slot))
    if expected is not None and side in ("L", "R"):
        expected += "." + side
    if expected is not None:
        return role != expected
    if side in ("L", "R") and role.endswith((".L", ".R")):
        return not role.endswith("." + side)
    return False


def _config(value, schema, path):
    core._object(value, path)
    if set(value) != set(schema):
        core.fail("schema", "Incorrect module configuration", path)
    for key, rule in schema.items():
        entry = value[key]
        if rule is bool:
            valid = type(entry) is bool
        elif isinstance(rule, tuple) and len(rule) == 3 and rule[0] is int:
            valid = type(entry) is int and rule[1] <= entry <= rule[2]
        else:
            valid = entry in rule if isinstance(entry, str) else False
        if not valid:
            core.fail("schema", "Invalid module parameter", path + "." + key)


def validate(profile):
    """Validate supported typed modules, preserving unsupported/legacy rows.

    Returns build-readiness evidence; missing landmarks are normal while
    constructing a character and must not prevent saving the profile.
    """
    records = profile["modules"]
    typed = {key: row for key, row in records.items() if row["type"] == RECORD_TYPE}
    unsupported = []
    missing = []
    unmanaged = []
    conflicts = []
    duplicate_slots = []
    from . import landmarks
    managed_points = landmarks.points(profile)
    cardinality = Counter()
    roots = []
    for key, row in typed.items():
        path = "modules." + key
        kind = row.get("module_type")
        if not isinstance(kind, str) or not kind:
            core.fail("schema", "Module type must be a nonempty identifier", path + ".module_type")
        if row["version"] != VERSION or kind not in SPECS:
            unsupported.append(key)
            continue
        allowed = {"id", "type", "version", "name", "module_type", "side", "config",
                   "landmark_refs", "parent_id", "parent_port", "self_port", "mirror_id"}
        required = allowed - {"parent_id", "parent_port", "self_port", "mirror_id"}
        if not required.issubset(row) or set(row) - allowed:
            core.fail("schema", "Incorrect typed module fields", path)
        core._name(row["name"], path + ".name")
        side = row["side"]
        if not isinstance(side, str) or not side.strip() or len(side) > 32:
            core.fail("schema", "Module side must be a short label", path + ".side")
        input_port, output_ports, slots, schema = SPECS[kind]
        _config(row["config"], schema, path + ".config")
        refs = row["landmark_refs"]
        core._object(refs, path + ".landmark_refs")
        if set(refs) - set(slots):
            core.fail("schema", "Unknown landmark slot", path + ".landmark_refs")
        for slot, landmark_id in refs.items():
            if not isinstance(landmark_id, str) or landmark_id not in profile["landmarks"]:
                core.fail("dangling_ref", "Missing module landmark", path + ".landmark_refs." + slot)
            point = managed_points.get(landmark_id)
            if point is None:
                unmanaged.append((key, slot))
            elif _role_conflict(row, slot, point):
                conflicts.append((key, slot))
        if len(set(refs.values())) != len(refs):
            duplicate_slots.append(key)
        missing.extend((key, slot) for slot in slots if slot not in refs)
        if kind == "root":
            roots.append(key)
            if any(field in row for field in ("parent_id", "parent_port", "self_port")):
                core.fail("schema", "Root module cannot have an attachment", path)
            continue
        if not all(field in row for field in ("parent_id", "parent_port", "self_port")):
            core.fail("schema", "Module requires a typed parent attachment", path)
        if row["self_port"] != input_port:
            core.fail("port_type", "Wrong module input port", path + ".self_port")
        parent_id = row["parent_id"]
        if parent_id not in typed:
            core.fail("port_type", "Module parent must be typed", path + ".parent_id")
        parent = typed[parent_id]
        parent_kind = parent.get("module_type")
        parent_spec = (SPECS.get(parent_kind) if parent["version"] == VERSION and
                       isinstance(parent_kind, str) else None)
        if parent_spec is None:
            unsupported.append(key)
            continue
        port = row["parent_port"]
        parent_output = parent_spec[1].get(port) if isinstance(port, str) else None
        if parent_output is None or parent_output[0] != input_port:
            core.fail("port_type", "Attachment ports are incompatible", path + ".parent_port")
        cardinality[(parent_id, port)] += 1
        capacity = parent_output[1]
        if capacity is not None and cardinality[(parent_id, port)] > capacity:
            core.fail("port_capacity", "Parent port has too many children", path + ".parent_port")
    if typed and len(roots) != 1 and not unsupported:
        core.fail("module_root", "Typed graph needs exactly one root")
    return {"typed_count": len(typed), "legacy_count": len(records) - len(typed),
            "unsupported": sorted(set(unsupported)),
            "missing_landmarks": [{"module_id": key, "slot": slot} for key, slot in missing],
            "unmanaged_landmarks": [{"module_id": key, "slot": slot} for key, slot in unmanaged],
            "role_conflicts": [{"module_id": key, "slot": slot} for key, slot in conflicts],
            "duplicate_slots": sorted(duplicate_slots),
            # ID presence does not verify the anatomy or prove a usable bind.
            "landmark_ids_present": bool(typed and not unsupported and not missing and
                                         not unmanaged and not conflicts and not duplicate_slots and
                                         len(records) == len(typed)),
            "anatomy_verified": False,
            "rig_generated": False}


def tree_rows(profile):
    """Present the saved module parent tree without relying on UI labels as IDs."""
    records = profile["modules"]
    rows = []
    for key, record in records.items():
        if record["type"] != RECORD_TYPE:
            continue
        depth = 0
        parent_id = record.get("parent_id")
        seen = {key}
        while parent_id in records and parent_id not in seen:
            seen.add(parent_id)
            depth += 1
            parent_id = records[parent_id].get("parent_id")
        rows.append({"id": key, "name": record.get("name", key),
                     "kind": record.get("module_type", "unknown"),
                     "parent_id": record.get("parent_id"),
                     "parent_port": record.get("parent_port"), "depth": depth})
    return rows


def inspect(profile):
    report = validate(profile)
    report["tree"] = tree_rows(profile)
    return report


def bind_landmark(profile, module_id, slot, landmark_id):
    """Plan one explicit slot binding; profile persistence is owned by core.apply."""
    from . import landmarks
    row = profile["modules"].get(module_id)
    if row is None or row.get("type") != RECORD_TYPE or row.get("version") != VERSION:
        core.fail("module_missing", "Choose a supported module", "module_id")
    kind = row.get("module_type")
    if kind not in SPECS:
        core.fail("module_unsupported", "Unsupported module type", "module_id")
    if slot not in SPECS[kind][2]:
        core.fail("module_slot", "Choose a slot of this module", "slot")
    point = landmarks.points(profile).get(landmark_id)
    if point is None:
        core.fail("unmanaged_landmark", "Choose a joint point on the registered body", "landmark_id")
    if _role_conflict(row, slot, point):
        core.fail("landmark_role", "Joint role or side does not match module slot", "landmark_id")
    refs = row["landmark_refs"]
    if landmark_id in (value for key, value in refs.items() if key != slot):
        core.fail("duplicate_module_point", "Distinct slots of a module need distinct joints", "landmark_id")
    candidate = copy.deepcopy(profile)
    candidate["modules"][module_id]["landmark_refs"][slot] = landmark_id
    report = validate(candidate)
    return {"modules": candidate["modules"], "report": report,
            "binding": {"module_id": module_id, "slot": slot, "landmark_id": landmark_id}}


def unbind_landmark(profile, module_id, slot):
    """Plan removing one binding, preserving its point and all other references."""
    row = profile["modules"].get(module_id)
    if row is None or row.get("type") != RECORD_TYPE or row.get("version") != VERSION:
        core.fail("module_missing", "Choose a supported module", "module_id")
    kind = row.get("module_type")
    if kind not in SPECS:
        core.fail("module_unsupported", "Unsupported module type", "module_id")
    if slot not in SPECS[kind][2]:
        core.fail("module_slot", "Choose a slot of this module", "slot")
    if slot not in row["landmark_refs"]:
        core.fail("module_slot_empty", "This module slot has no point binding", "slot")
    candidate = copy.deepcopy(profile)
    landmark_id = candidate["modules"][module_id]["landmark_refs"].pop(slot)
    return {"modules": candidate["modules"], "report": validate(candidate),
            "binding": {"module_id": module_id, "slot": slot, "landmark_id": landmark_id}}


def auto_bind_roles(profile):
    """Plan recognized humanoid role links without replacing manual bindings.

    Repeated same-side limbs remain unresolved rather than sharing a single
    shoulder/elbow/wrist with several physical limbs.
    """
    from . import landmarks
    before = validate(profile)
    if not before["typed_count"] or before["legacy_count"] or before["unsupported"]:
        core.fail("module_unsupported", "Choose a supported typed module graph first")
    by_role = {row["role"]: key for key, row in landmarks.points(profile).items() if row.get("role")}
    candidate = copy.deepcopy(profile)
    counts = Counter((row["module_type"], row["side"], slot)
                     for row in candidate["modules"].values()
                     for slot in SPECS[row["module_type"]][2]
                     if (row["module_type"], slot) in _ROLE_SLOTS)
    assigned, skipped = [], []
    for module_id, row in candidate["modules"].items():
        kind, side = row["module_type"], row["side"]
        for slot in SPECS[kind][2]:
            stem = _ROLE_SLOTS.get((kind, slot))
            if stem is None:
                continue
            role = stem + "." + side if side in ("L", "R") else stem
            point_id = by_role.get(role)
            if point_id is None:
                skipped.append({"module_id": module_id, "slot": slot,
                                "role": role, "reason": "point_missing"})
                continue
            if counts[(kind, side, slot)] > 1:
                skipped.append({"module_id": module_id, "slot": slot,
                                "role": role, "reason": "repeated_limb"})
                continue
            current = row["landmark_refs"].get(slot)
            if current is not None:
                if current != point_id:
                    skipped.append({"module_id": module_id, "slot": slot,
                                    "role": role, "reason": "manual_binding"})
                continue
            if point_id in row["landmark_refs"].values():
                skipped.append({"module_id": module_id, "slot": slot,
                                "role": role, "reason": "duplicate_in_module"})
                continue
            row["landmark_refs"][slot] = point_id
            assigned.append({"module_id": module_id, "slot": slot,
                             "role": role, "landmark_id": point_id})
    report = validate(candidate)
    return {"modules": candidate["modules"], "assigned": assigned,
            "skipped": skipped, "report": report}


def _record(profile, label, kind, parent=None, port=None, side="C", **config):
    key = str(uuid.uuid5(uuid.UUID(profile["id"]), "rig-studio:rs3:" + label))
    record = {"id": key, "type": RECORD_TYPE, "version": VERSION,
              "name": label, "module_type": kind, "side": side,
              "config": config, "landmark_refs": {}}
    if parent is not None:
        record.update(parent_id=parent, parent_port=port, self_port=SPECS[kind][0])
    return key, record


def template(profile, template_id):
    """Plan a repeatable graph with stable IDs. Does not write the profile."""
    if template_id not in TEMPLATES:
        core.fail("schema", "Unknown module template", "template_id")
    if profile["modules"]:
        core.fail("module_conflict", "Apply a template to an empty module graph")
    records = {}

    def add(label, kind, parent=None, port=None, side="C", **config):
        key, row = _record(profile, label, kind, parent, port, side, **config)
        records[key] = row
        return key

    root = add("Root", "root")
    pelvis = add("Pelvis", "pelvis", root, "pelvis")
    spine = add("Spine", "spine", pelvis, "spine", segments=4)
    neck = add("Neck", "neck", spine, "neck", segments=2)
    head = add("Head", "head", neck, "head")
    add("Look", "look", head, "look")
    arm_count = 4 if template_id == "synthetic_six_limb" else 2
    for index in range(arm_count):
        side = "L" if index % 2 == 0 else "R"
        suffix = f"{side}.{index // 2 + 1}"
        clavicle = add(f"Clavicle.{suffix}", "clavicle", spine, "clavicle", side=side)
        arm = add(f"Arm.{suffix}", "arm", clavicle, "arm", side=side,
                  ik_fk=True, twist_segments=2)
        add(f"Hand.{side}.{index // 2 + 1}", "hand", arm, "hand", side=side,
            digits=5, phalanges=3)
    for side in ("L", "R"):
        add(f"Leg.{side}", "leg", pelvis, "leg", side=side, ik_fk=True,
            stance="digitigrade" if template_id == "biped_animal" else "plantigrade")
    if template_id == "biped_animal":
        add("Tail", "fk_chain", pelvis, "chain", segments=8)
    candidate = copy.deepcopy(profile)
    candidate["modules"] = records
    report = validate(candidate)
    return {"template_id": template_id, "modules": records,
            "report": report, "tree": tree_rows(candidate)}
