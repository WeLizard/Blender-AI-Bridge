"""Main-thread Blender adapter. UI and local agents use the same execute API."""
import threading
import sys
import hashlib
import uuid
import copy
from bpy.app.handlers import persistent
from . import core, model, workspace, landmarks, modules, extensions

STORE_PROPERTY = "rig_studio_profiles"
OWNER_TAG = "rig_studio_character_id"
PROBE_TAG = "rig_studio_probe"
_SCENE_SESSIONS = {}


@persistent
def invalidate_scene_sessions(*_args):
    """Undo/redo/load may recreate an earlier store with the same revision (ABA)."""
    _SCENE_SESSIONS.clear()
    from . import agent_view
    agent_view.clear()
    ui_module = sys.modules.get(__package__ + ".ui")
    if ui_module is not None and hasattr(ui_module, "_FACE_SNAPSHOTS"):
        ui_module._FACE_SNAPSHOTS.clear()


def _scene_token(scene, serialized):
    key = scene.as_pointer()
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    existing = _SCENE_SESSIONS.get(key)
    if existing is None or existing[0] != digest:
        existing = (digest, str(uuid.uuid4()))
        _SCENE_SESSIONS[key] = existing
    return existing[1]


def _record_scene_write(scene, serialized):
    _SCENE_SESSIONS[scene.as_pointer()] = (
        hashlib.sha256(serialized.encode("utf-8")).hexdigest(), str(uuid.uuid4()))


def _commit_model_store(context, original, token, candidate, response, transaction):
    """Persist profile and working copy as one host transaction."""
    encoded = core.dumps(candidate, core.MAX_STORE_BYTES)
    try:
        setattr(context.scene, STORE_PROPERTY, encoded)
        _record_scene_write(context.scene, encoded)
        model.commit_registration(transaction)
        working = transaction.get("working", []) or transaction.get("old_working", [])
        for obj in list(context.selected_objects):
            obj.select_set(False)
        for obj in working:
            obj.select_set(True)
        if working:
            context.view_layer.objects.active = working[0]
        context.view_layer.update()
        committed_profile = core._profile(candidate, response["result"]["character_id"])
        model.current_model(committed_profile, context)
        response["result"]["model"] = committed_profile["settings"]["model"]
        response["result"]["actual_height_m"] = response["result"]["model"]["height"]["measured_m"]
        response["result"]["working_objects"] = [obj.name for obj in working]
    except Exception:
        setattr(context.scene, STORE_PROPERTY, original)
        _SCENE_SESSIONS[context.scene.as_pointer()] = (
            hashlib.sha256(original.encode("utf-8")).hexdigest(), token)
        # execute owns object rollback through pending_model_transaction, including
        # failures before this commit helper is reached. Do not remove RNA twice.
        raise
    # The new model is committed. Cleanup may partially delete the retired set;
    # restoring its old profile after that point would bind missing objects.
    try:
        model.finalize_registration(transaction)
    except Exception as exc:
        response["result"]["cleanup_pending"] = True
        response["result"]["cleanup_warning"] = str(exc)[:512]
    return response


def _model_profile_write(store, profile, new_model, context, original, token,
                         transaction, *, command_name):
    settings = dict(profile["settings"])
    settings["model"] = new_model
    patch = {"settings": settings}
    patch.update(transaction.get("profile_patch", {}))
    candidate, response = core.apply(store, {"command": "profile.update",
        "character_id": profile["id"], "expected_revision": profile["revision"],
        "patch": patch})
    if not response["ok"]:
        model.rollback_registration(transaction)
        return response
    candidate["journal"][-1]["command"] = command_name
    core.validate_store(candidate)
    return _commit_model_store(context, original, token, candidate, response, transaction)


def _operator_exists(operator):
    try:
        operator.get_rna_type()
        return True
    except (RuntimeError, AttributeError):
        return False


def capabilities():
    import bpy
    import addon_utils
    modules = addon_utils.modules(refresh=False)
    rigify_modules = [m.__name__ for m in modules
                      if m.__name__ == "rigify" or m.__name__.endswith(".rigify")]
    faceit_modules = [m.__name__ for m in modules if "faceit" in m.__name__.lower()]
    enabled = [name for name in rigify_modules if addon_utils.check(name)[1]]
    _, base = core.apply(core.empty_store(), {"command": "capabilities"})
    result = base["result"]
    result.update({"host": {"version": bpy.app.version_string,
                            "version_tuple": list(bpy.app.version)},
                   "rigify": {"detected": bool(rigify_modules), "modules": rigify_modules,
                              "enabled": bool(enabled),
                              "usable": bool(enabled) and _operator_exists(
                                  bpy.ops.object.armature_basic_human_metarig_add)
                              and _operator_exists(bpy.ops.pose.rigify_generate)},
                   "faceit": {"detected": bool(faceit_modules), "modules": faceit_modules,
                              "enabled": any(addon_utils.check(n)[1] for n in faceit_modules),
                              "usable": False, "reason": "RS1 discovers Faceit only; no Faceit adapter"}})
    from . import agent_camera
    result["commands"].extend(agent_camera.COMMANDS)
    result["commands"].extend(extensions.command_names())
    result["extensions"] = list(extensions.command_names())
    return result


def _owned(item, character_id):
    return item.get(OWNER_TAG) == character_id and item.get(PROBE_TAG) == 1


def _generate_rig():
    import bpy
    return bpy.ops.pose.rigify_generate()


def _face_collect(context, profile):
    """Read authoring evidence without triggering evaluation or assigning any IDs."""
    from . import face_inventory
    registered = profile["settings"].get("model")
    if registered is None:
        core.fail("source_missing", "Register source meshes before inspecting facial keys")
    if registered.get("version") == 2:
        authoring = model.authoring_uuid_map(profile, context)
        collected = face_inventory.collect(registered["source"], objects=authoring.values())
    else:
        # Version 1 profiles still bind directly to their original registered meshes.
        collected = face_inventory.collect(registered["source"])
    for source in collected["source_evidence"]["sources"]:
        if source["object"]["name"] not in context.scene.objects:
            core.fail("source_missing", "Registered facial source is not in this scene", source["uuid"])
    return collected


def _face_read_result(profile, collected):
    from . import face_mapping
    result = {"character_id": profile["id"], "profile_revision": profile["revision"],
              "inventory": collected["inventory"], "source_evidence": face_mapping.source_summary(collected),
              "sources": [{"source_uuid": row["uuid"], "name": row["object"]["name"],
                           "basis_key": (row.get("keys") or {}).get("reference_key")}
                          for row in collected["source_evidence"]["sources"]],
              "unsupported": collected["unsupported"], "facial_rig_generated": False,
              "deformation_verified": False, "export_verified": False}
    result.update(face_mapping.mapping_status(profile["settings"].get("face"), collected))
    core._bounded(result)
    return result


def _build_probe(command, context, store):
    import bpy
    import addon_utils
    import uuid
    allowed = {"command", "character_id", "expected_revision", "rigify_module",
               "expected_scene_token"}
    if set(command) - allowed:
        core.fail("schema", "Unknown diagnostic command fields")
    character_id = command.get("character_id")
    profile = core._profile(store, character_id)
    core._expected(command, profile)
    if profile["settings"].get("model"):
        model.current_model(profile, context)
    if context.mode != "OBJECT":
        core.fail("context", "Diagnostic requires Object Mode; source mode is preserved")
    # Strict identity tags, never names: colliding artist objects are untouched.
    owned = [c for c in bpy.data.collections if _owned(c, character_id)]
    if len(owned) > 1:
        core.fail("ownership", "Multiple owned diagnostic collections; inspect before rebuilding")
    if owned:
        collection = owned[0]
        if collection.name not in context.scene.collection.children:
            core.fail("ownership", "Diagnostic collection belongs to another scene")
        meta = next((o for o in collection.all_objects
                     if _owned(o, character_id) and o.get("rig_studio_role") == "metarig"), None)
        rig = next((o for o in collection.all_objects
                    if _owned(o, character_id) and o.get("rig_studio_role") == "generated_rig"), None)
        if meta and rig and meta.type == "ARMATURE" and rig.type == "ARMATURE" and getattr(
                meta.data, "rigify_target_rig", None) == rig:
            return {"diagnostic_only": True, "reused": True, "collection": collection.name,
                    "metarig": meta.name, "rig": rig.name, "bones": len(rig.data.bones),
                    "character_id": character_id, "source_revision": profile["revision"]}
        core.fail("ownership", "Owned diagnostic is incomplete; refusing destructive replacement")
    caps = capabilities()["rigify"]
    module = command.get("rigify_module")
    if module is None:
        module = caps["modules"][0] if caps["modules"] else None
    if not isinstance(module, str) or module not in caps["modules"]:
        core.fail("capability", "Rigify module is not installed")
    was_default, was_enabled = addon_utils.check(module)
    groups = ("objects", "collections", "armatures", "meshes", "texts", "actions", "materials")
    before = {name: set(getattr(bpy.data, name)) for name in groups}
    selected = list(context.selected_objects)
    active = context.view_layer.objects.active
    active_layer = context.view_layer.active_layer_collection
    cursor = context.scene.cursor.location.copy()
    collection = None
    try:
        if not was_enabled:
            enabled_module = addon_utils.enable(module, default_set=True, persistent=False)
            if enabled_module is None or not addon_utils.check(module)[1]:
                core.fail("capability", "Rigify registration failed; diagnostic was not attempted")
        if not _operator_exists(bpy.ops.object.armature_basic_human_metarig_add) or not _operator_exists(
                bpy.ops.pose.rigify_generate):
            core.fail("capability", "Rigify basic-human/generate operators are unavailable")
        collection = bpy.data.collections.new("RS1 Probe " + character_id[:8])
        collection[OWNER_TAG], collection[PROBE_TAG] = character_id, 1
        collection["rig_studio_build_id"] = str(uuid.uuid4())
        context.scene.collection.children.link(collection)
        context.view_layer.update()
        layer = next(child for child in context.view_layer.layer_collection.children if child.collection == collection)
        context.view_layer.active_layer_collection = layer
        for obj in selected:
            obj.select_set(False)
        context.scene.cursor.location = (0, 0, 0)
        # A direct collection override contains all generated assets in a separate scope.
        with context.temp_override(collection=collection):
            status = bpy.ops.object.armature_basic_human_metarig_add()
            if "FINISHED" not in status:
                core.fail("build_failed", "Rigify metarig operator did not finish")
            meta = context.view_layer.objects.active
            if meta is None or meta.type != "ARMATURE" or meta in before["objects"]:
                core.fail("build_failed", "Rigify did not create an isolated metarig")
            meta.name = "RS1 Metarig " + character_id[:8]
            meta["rig_studio_role"] = "metarig"
            widgets = bpy.data.collections.new("RS1 Widgets " + collection["rig_studio_build_id"])
            widgets.hide_render = True
            collection.children.link(widgets)
            meta.data.rigify_widgets_collection = widgets
            # Rigify's widget helper searches globally by name. Use a fresh namespace
            # and a precreated owned collection to prevent upstream legacy-name reuse.
            basename = "RS1-" + collection["rig_studio_build_id"]
            while any(o.name == basename or o.name.startswith("WGT-" + basename + "_") for o in bpy.data.objects):
                basename = "RS1-" + str(uuid.uuid4())
            meta.data.rigify_rig_basename = basename
            context.view_layer.update()
            status = _generate_rig()
            if "FINISHED" not in status:
                core.fail("build_failed", "Rigify generation did not finish")
            rig = meta.data.rigify_target_rig
            if rig is None or rig in before["objects"] or rig.type != "ARMATURE":
                core.fail("build_failed", "Rigify did not produce an isolated rig")
            rig.name = "RS1 Rig " + character_id[:8]
            rig["rig_studio_role"] = "generated_rig"
        # Widgets may be placed in sibling collections by upstream Rigify. Move only
        # freshly created collections/objects and tag all owned assets for safe reuse.
        new_collections = set(bpy.data.collections) - before["collections"]
        for child in new_collections - {collection}:
            if child.name not in collection.children:
                collection.children.link(child)
            for parent in list(bpy.data.collections):
                if parent not in new_collections and child.name in parent.children:
                    parent.children.unlink(child)
            if child.name in context.scene.collection.children:
                context.scene.collection.children.unlink(child)
        for obj in set(bpy.data.objects) - before["objects"]:
            obj[OWNER_TAG], obj[PROBE_TAG] = character_id, 1
            if not any(c in new_collections for c in obj.users_collection):
                collection.objects.link(obj)
            for parent in list(obj.users_collection):
                if parent not in new_collections:
                    parent.objects.unlink(obj)
        for child in new_collections - {collection}:
            # Child collections are assets of this build, not separate root probes.
            child["rig_studio_build_id"] = collection["rig_studio_build_id"]
        context.view_layer.update()
        return {"diagnostic_only": True, "reused": False, "collection": collection.name,
                "metarig": meta.name, "rig": rig.name, "bones": len(rig.data.bones),
                "character_id": character_id, "source_revision": profile["revision"]}
    except Exception:
        if context.view_layer.objects.active and context.view_layer.objects.active.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        context.view_layer.active_layer_collection = active_layer
        # Rollback only IDs created by this synchronous explicit diagnostic.
        for name in groups:
            for item in list(set(getattr(bpy.data, name)) - before[name]):
                getattr(bpy.data, name).remove(item, do_unlink=True)
        if not was_enabled:
            if addon_utils.check(module)[1]:
                addon_utils.disable(module, default_set=not was_default)
            else:
                # Blender marks failed enables disabled even when register partially
                # succeeded. Attempt upstream unregister once; never retry enable.
                failed_module = sys.modules.get(module)
                if failed_module is not None:
                    try:
                        failed_module.unregister()
                    except Exception:
                        pass
                if not was_default and module in context.preferences.addons:
                    context.preferences.addons.remove(context.preferences.addons[module])
        raise
    finally:
        context.view_layer.active_layer_collection = active_layer
        context.scene.cursor.location = cursor
        if context.view_layer.objects.active and context.view_layer.objects.active.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        for obj in list(context.selected_objects):
            obj.select_set(False)
        for obj in selected:
            if obj.name in context.view_layer.objects:
                obj.select_set(True)
        context.view_layer.objects.active = active


def execute(command, context=None):
    """Execute on Blender main thread. GUI operators provide native undo.

    Calling directly is intended for automation and does not push GUI undo steps.
    Use bpy.ops.rig_studio.command(command_json=...) for native GUI undo.
    All errors are JSON responses; failed core writes leave scene string untouched.
    """
    pending_model_transaction = None
    try:
        if threading.current_thread() is not threading.main_thread():
            core.fail("thread", "Blender commands must run on the main thread")
        import bpy
        context = context or bpy.context
        core._bounded(command)
        core._object(command, "command")
        op = command.get("command")
        if isinstance(op, str) and op.startswith("camera."):
            from . import agent_camera
            if op not in agent_camera.COMMANDS:
                core.fail("schema", "Unknown camera command")
            return core.success(agent_camera.execute(context, command))
        if op in {"view.navigate", "view.observe", "view.locate"}:
            from . import agent_view, live_view
            handler = {"view.navigate": live_view.navigate, "view.observe": live_view.observe,
                       "view.locate": agent_view.locate}[op]
            return core.success(handler(context, command))
        if op in {"window.inspect", "window.restore", "view.inspect", "view.capture"}:
            from . import window, view
            fields = {"window.inspect": {"command"},
                      "window.restore": {"command", "hwnd"},
                      "view.inspect": {"command"},
                      "view.capture": {"command", "window_id", "area_id", "path",
                                       "kind", "overwrite"}}[op]
            if set(command) - fields:
                core.fail("schema", "Unknown window/view command fields")
            if op == "window.inspect":
                return core.success(window.inspect(context))
            if op == "window.restore":
                return core.success(window.restore(command.get("hwnd")))
            if op == "view.inspect":
                from . import live_view
                return core.success(live_view.inspect(context))
            return core.success(view.capture(context, command))
        if command.get("command") == "capabilities":
            if set(command) != {"command"}:
                core.fail("schema", "Unknown capability command fields")
            return core.success(capabilities())
        if not hasattr(context.scene, STORE_PROPERTY):
            core.fail("not_registered", "Register Rig Studio before executing profile commands")
        original = getattr(context.scene, STORE_PROPERTY)
        store = core.read_store(original)
        token = _scene_token(context.scene, original)
        expected_token = command.get("expected_scene_token")
        if expected_token is not None and expected_token != token:
            core.fail("stale_session", "Scene was changed or undone; read the profile again")
        op = command.get("command")
        if op == "face.inspect":
            core._keys(command, {"command", "character_id"}, "command")
            profile = core._profile(store, command["character_id"])
            return core.success(_face_read_result(profile, _face_collect(context, profile)))
        if op in {"face.mapping.preview", "face.mapping.apply"}:
            fields = {"command", "character_id", "expected_revision", "expected_scene_token", "mapping"}
            if op == "face.mapping.apply":
                fields.add("expected_plan_fingerprint")
            core._keys(command, fields, "command")
            profile = core._profile(store, command["character_id"])
            core._expected(command, profile)
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            from . import face_mapping
            collected = _face_collect(context, profile)
            summary = face_mapping.source_summary(collected)
            mapping, fingerprint = face_mapping.plan_fingerprint(command["mapping"], collected["inventory"],
                source_evidence=summary, profile_revision=profile["revision"], scene_token=token,
                character_id=profile["id"])
            face_mapping.validate_reference_targets(mapping, collected)
            plan = {"character_id": profile["id"], "profile_revision": profile["revision"],
                    "scene_token": token, "mapping": mapping, "plan_fingerprint": fingerprint,
                    "source_evidence": summary, "unsupported": collected["unsupported"],
                    "ready_for_apply": not collected["unsupported"], "facial_rig_generated": False,
                    "deformation_verified": False, "export_verified": False}
            core._bounded(plan)
            if op == "face.mapping.preview":
                return core.success(plan)
            if not isinstance(command["expected_plan_fingerprint"], str) or command["expected_plan_fingerprint"] != fingerprint:
                core.fail("stale_plan", "Read face.mapping.preview and pass its fingerprint")
            if collected["unsupported"]:
                core.fail("face_unsupported", "Facial source evidence is incomplete; inspect unsupported details")
            settings = copy.deepcopy(profile["settings"])
            settings["face"] = {"schema_version": 1, "mapping": mapping, "source_evidence": summary}
            candidate, response = core.apply(store, {"command": "profile.update", "character_id": profile["id"],
                "expected_revision": profile["revision"], "patch": {"settings": settings}})
            if not response["ok"]:
                return response
            candidate["journal"][-1]["command"] = op
            core.validate_store(candidate)
            encoded = core.dumps(candidate, core.MAX_STORE_BYTES)
            response["result"]["face"] = _face_read_result(response["result"]["profile"], collected)
            try:
                setattr(context.scene, STORE_PROPERTY, encoded)
                _record_scene_write(context.scene, encoded)
            except Exception:
                setattr(context.scene, STORE_PROPERTY, original)
                _SCENE_SESSIONS[context.scene.as_pointer()] = (
                    hashlib.sha256(original.encode("utf-8")).hexdigest(), token)
                raise
            return response
        if op == "region.inspect":
            core._keys(command, {"command", "character_id"}, "command")
            from . import region_semantics
            result = region_semantics.inspect(core._profile(store, command["character_id"]), context)
            core._bounded(result)
            return core.success(result)
        if op in {"region.assign_station", "region.preview_interval", "region.accept_interval"}:
            from . import region_semantics
            profile = core._profile(store, command.get("character_id"))
            core._expected(command, profile)
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            if op == "region.assign_station":
                return execute(region_semantics.assign_station(profile, command, context), context)
            if op == "region.preview_interval":
                result = region_semantics.preview_interval(profile, command, context)
                core._bounded(result)
                return core.success(result)
            return execute(region_semantics.accept_interval(profile, command, context), context)
        if op in {"landmark.propose", "landmark.suggest_geometry", "landmark.accept_geometry", "region.preview_ring", "region.accept_ring"}:
            if op != "landmark.propose":
                from . import geometry_suggestion_host
                geometry_suggestion_host.validate_command(command)
            profile = core._profile(store, command.get("character_id"))
            core._expected(command, profile)
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            landmarks.preflight(profile, context)
            if op == "landmark.accept_geometry":
                mutation = geometry_suggestion_host.accept(profile, command, context)
                return execute(mutation, context)
            if op == "landmark.suggest_geometry":
                result = geometry_suggestion_host.suggest(profile, command, context)
                core._bounded(result)
                return core.success(result)
            if op == "region.preview_ring":
                result = geometry_suggestion_host.preview_ring(profile, command, context)
                core._bounded(result)
                return core.success(result)
            if op == "region.accept_ring":
                mutation = geometry_suggestion_host.accept_ring(profile, command, context)
                return execute(mutation, context)
            return core.success(landmarks.propose(profile, command))
        extension = extensions.command(op)
        if extension is not None:
            extensions.validate_fields(extension, command)
            profile = core._profile(store, command["character_id"])
            core._expected(command, profile)
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            current_model = model.current_model(profile, context)
            result = extension.handler(context, copy.deepcopy(profile),
                                       copy.deepcopy(command), current_model)
            core._bounded(result)
            if extension.access == "profile_write":
                core._object(result, "patch")
                response = execute({"command": "profile.update", "character_id": profile["id"],
                    "expected_revision": profile["revision"],
                    "expected_scene_token": expected_token, "patch": result}, context)
                if response["ok"]:
                    response["result"]["extension_command"] = op
                return response
            return core.success(result)
        if op == "landmark.inspect":
            core._keys(command, {"command", "character_id"}, "command")
            return core.success(landmarks.inspect(core._profile(store, command["character_id"]), context))
        if op == "module.inspect":
            core._keys(command, {"command", "character_id"}, "command")
            return core.success(modules.inspect(core._profile(store, command["character_id"])))
        if op in {"module.bind", "module.unbind"}:
            fields = {"command", "character_id", "expected_revision",
                      "expected_scene_token", "module_id", "slot"}
            if op == "module.bind":
                fields.add("landmark_id")
            core._keys(command, fields, "command")
            profile = core._profile(store, command["character_id"])
            core._expected(command, profile)
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            landmarks.preflight(profile, context)
            if op == "module.bind":
                plan = modules.bind_landmark(profile, command["module_id"],
                                             command["slot"], command["landmark_id"])
            else:
                plan = modules.unbind_landmark(profile, command["module_id"], command["slot"])
            candidate, response = core.apply(store, {"command": "profile.update",
                "character_id": profile["id"], "expected_revision": profile["revision"],
                "patch": {"modules": plan["modules"]}})
            if response["ok"]:
                encoded = core.dumps(candidate, core.MAX_STORE_BYTES)
                setattr(context.scene, STORE_PROPERTY, encoded)
                _record_scene_write(context.scene, encoded)
                response["result"]["binding"] = plan["binding"]
                response["result"]["module_report"] = plan["report"]
            return response
        if op in {"module.auto_bind.preview", "module.auto_bind.apply"}:
            core._keys(command, {"command", "character_id", "expected_revision",
                                 "expected_scene_token"}, "command")
            profile = core._profile(store, command["character_id"])
            core._expected(command, profile)
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            landmarks.preflight(profile, context)
            plan = modules.auto_bind_roles(profile)
            if op == "module.auto_bind.preview" or not plan["assigned"]:
                return core.success(plan)
            candidate, response = core.apply(store, {"command": "profile.update",
                "character_id": profile["id"], "expected_revision": profile["revision"],
                "patch": {"modules": plan["modules"]}})
            if response["ok"]:
                encoded = core.dumps(candidate, core.MAX_STORE_BYTES)
                setattr(context.scene, STORE_PROPERTY, encoded)
                _record_scene_write(context.scene, encoded)
                response["result"]["assigned"] = plan["assigned"]
                response["result"]["skipped"] = plan["skipped"]
                response["result"]["module_report"] = plan["report"]
            return response
        if op in {"weights.preview", "weights.candidate", "weights.inspect", "weights.pose_check"}:
            fields = {"command", "character_id", "expected_revision", "expected_scene_token",
                      "domains", "top_k"}
            if op == "weights.candidate":
                fields.add("expected_plan_fingerprint")
            core._keys(command, fields, "command")
            profile = core._profile(store, command["character_id"])
            core._expected(command, profile)
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            anchor = landmarks.preflight(profile, context)
            from . import fit_plan, rigify_candidate, weights_candidate
            matrix = [float(value) for row in anchor.matrix_world for value in row]
            fit = fit_plan.preview(profile, matrix)
            rigify_candidate.guard(profile, fit, fit["plan_fingerprint"])
            plan = weights_candidate.preview(context, profile, fit, command["domains"], command["top_k"])
            if op == "weights.preview":
                plan["scene_token"] = expected_token
                return core.success(plan)
            if op == "weights.inspect":
                return core.success(weights_candidate.inspect(context, profile, plan))
            if op == "weights.pose_check":
                return core.success(weights_candidate.pose_check(context, profile, plan))
            candidate = copy.deepcopy(store)
            candidate["journal"].append({"command": op, "character_id": profile["id"],
                "from_revision": profile["revision"], "to_revision": profile["revision"]})
            candidate["journal"] = candidate["journal"][-100:]
            core.validate_store(candidate)
            encoded = core.dumps(candidate, core.MAX_STORE_BYTES)

            def commit_weights(_result):
                try:
                    setattr(context.scene, STORE_PROPERTY, encoded)
                    _record_scene_write(context.scene, encoded)
                except Exception:
                    setattr(context.scene, STORE_PROPERTY, original)
                    _SCENE_SESSIONS[context.scene.as_pointer()] = (
                        hashlib.sha256(original.encode("utf-8")).hexdigest(), token)
                    raise

            return core.success(weights_candidate.build(context, profile, plan,
                command["expected_plan_fingerprint"], commit_weights))
        if op == "rig.fit.candidate":
            core._keys(command, {"command", "character_id", "expected_revision",
                                 "expected_scene_token", "expected_plan_fingerprint"}, "command")
            profile = core._profile(store, command["character_id"])
            core._expected(command, profile)
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            anchor = landmarks.preflight(profile, context)
            from . import fit_plan, rigify_candidate
            matrix = [float(value) for row in anchor.matrix_world for value in row]
            plan = fit_plan.preview(profile, matrix)
            rigify_candidate.guard(profile, plan, command["expected_plan_fingerprint"])
            candidate = copy.deepcopy(store)
            candidate["journal"].append({"command": op, "character_id": profile["id"],
                "from_revision": profile["revision"], "to_revision": profile["revision"]})
            candidate["journal"] = candidate["journal"][-100:]
            core.validate_store(candidate)
            encoded = core.dumps(candidate, core.MAX_STORE_BYTES)

            def commit(_result):
                try:
                    setattr(context.scene, STORE_PROPERTY, encoded)
                    _record_scene_write(context.scene, encoded)
                except Exception:
                    setattr(context.scene, STORE_PROPERTY, original)
                    _SCENE_SESSIONS[context.scene.as_pointer()] = (
                        hashlib.sha256(original.encode("utf-8")).hexdigest(), token)
                    raise

            return core.success(rigify_candidate.build(context, profile, plan, anchor, commit))
        if op == "rig.fit.preview":
            core._keys(command, {"command", "character_id", "expected_revision",
                                 "expected_scene_token"}, "command")
            profile = core._profile(store, command["character_id"])
            core._expected(command, profile)
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            anchor = landmarks.preflight(profile, context)
            from . import fit_plan
            matrix = [float(value) for row in anchor.matrix_world for value in row]
            result = fit_plan.preview(profile, matrix)
            result["scene_token"] = expected_token
            return core.success(result)
        if op in {"module.template.preview", "module.template.apply"}:
            core._keys(command, {"command", "character_id", "expected_revision",
                                 "expected_scene_token", "template_id"}, "command")
            profile = core._profile(store, command["character_id"])
            core._expected(command, profile)
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            plan = modules.template(profile, command["template_id"])
            if op == "module.template.preview":
                return core.success(plan)
            candidate, response = core.apply(store, {"command": "profile.update",
                "character_id": profile["id"], "expected_revision": profile["revision"],
                "patch": {"modules": plan["modules"]}})
            if response["ok"]:
                encoded = core.dumps(candidate, core.MAX_STORE_BYTES)
                setattr(context.scene, STORE_PROPERTY, encoded)
                _record_scene_write(context.scene, encoded)
                response["result"]["template_id"] = command["template_id"]
            return response
        if op in landmarks.MUTATIONS:
            profile = core._profile(store, command.get("character_id"))
            core._expected(command, profile)
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            anchor = landmarks.preflight(profile, context)
            patch = landmarks.transition(profile, command, anchor)
            candidate, response = core.apply(store, {"command": "profile.update",
                "character_id": profile["id"], "expected_revision": profile["revision"],
                "patch": patch}, landmark_action=op)
            if response["ok"]:
                encoded = core.dumps(candidate, core.MAX_STORE_BYTES)
                setattr(context.scene, STORE_PROPERTY, encoded)
                _record_scene_write(context.scene, encoded)
            return response
        if op == "model.inspect":
            if set(command) - {"command", "character_id"}:
                core.fail("schema", "Unknown model.inspect fields")
            result = model.inspect(context)
            if "character_id" in command:
                result["model"] = model.current_model(core._profile(store, command["character_id"]), context)
            return core.success(result)
        if op == "workspace.open":
            if set(command) - {"command", "character_id"}:
                core.fail("schema", "Unknown workspace.open fields")
            profile = core._profile(store, command["character_id"]) if "character_id" in command else None
            return core.success(workspace.open_workspace(context, profile))
        if op == "model.setup":
            if set(command) - {"command", "name", "frame", "export_target", "roles",
                               "target_height_m", "expected_scene_token"}:
                core.fail("schema", "Unknown model.setup fields", "command")
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            created_store, created = core.apply(store, {key: value for key, value in command.items()
                if key in {"name", "frame", "export_target"}} | {"command": "profile.create"})
            if not created["ok"]:
                return created
            profile = created["result"]["profile"]
            new_model, transaction = model.register({"command": "model.register",
                "character_id": profile["id"], "roles": command["roles"],
                "target_height_m": command.get("target_height_m")}, context, profile)
            pending_model_transaction = transaction
            profile["settings"]["model"] = new_model
            core.validate_profile(profile)
            created_store["characters"][profile["id"]] = copy.deepcopy(profile)
            created_store["journal"][-1]["command"] = "profile.setup"
            core.validate_store(created_store)
            result = _commit_model_store(context, original, token, created_store, created, transaction)
            pending_model_transaction = None
            return result
        if op in {"model.register", "model.refresh", "model.set_height"}:
            profile = core._profile(store, command.get("character_id"))
            core._expected(command, profile)
            if expected_token is None:
                core.fail("stale_session", "Read profile and pass expected_scene_token")
            if op == "model.register":
                if profile["settings"].get("model") is not None:
                    core.fail("model_registered", "A model is already registered; use target height or refresh")
                new_model, transaction = model.register(command, context, profile)
                pending_model_transaction = transaction
            elif op == "model.set_height":
                new_model, transaction = model.set_height(command, context, profile)
                pending_model_transaction = transaction
                if transaction.get("reused"):
                    working = transaction["old_working"]
                    for obj in list(context.selected_objects):
                        obj.select_set(False)
                    for obj in working:
                        obj.select_set(True)
                    if working:
                        context.view_layer.objects.active = working[0]
                    result = {"character_id": profile["id"], "profile": copy.deepcopy(profile),
                              "model": new_model, "actual_height_m": new_model["height"]["measured_m"],
                              "working_objects": [obj.name for obj in working], "reused": True}
                    return core.success(result)
            else:
                if set(command) != {"command", "character_id", "expected_revision", "expected_scene_token"}:
                    core.fail("schema", "Unknown model.refresh fields")
                new_model, transaction = model.refreshed_model(profile, context)
                pending_model_transaction = transaction
            result = _model_profile_write(store, profile, new_model, context, original, token,
                                           transaction, command_name=op)
            pending_model_transaction = None
            return result
        if command.get("command") == "rig.build_probe":
            # Preflight capacity before any bpy mutation. Build does not revise the
            # authoritative profile or replace its previous snapshot.
            profile = core._profile(store, command.get("character_id"))
            core._expected(command, profile)
            candidate = core.loads(core.dumps(store, core.MAX_STORE_BYTES), core.MAX_STORE_BYTES)
            candidate["journal"].append({"command": "rig.build_probe", "character_id": profile["id"],
                                         "from_revision": profile["revision"], "to_revision": profile["revision"]})
            candidate["journal"] = candidate["journal"][-100:]
            core.validate_store(candidate)
            encoded = core.dumps(candidate, core.MAX_STORE_BYTES)
            result = _build_probe(command, context, store)
            setattr(context.scene, STORE_PROPERTY, encoded)
            _record_scene_write(context.scene, encoded)
            return core.success(result)
        if op == "profile.read":
            candidate, response = core.apply(store, command)
            if response["ok"]:
                response["result"]["scene_token"] = token
            return response
        if expected_token is not None:
            command = {key: value for key, value in command.items() if key != "expected_scene_token"}
        candidate, response = core.apply(store, command)
        if response["ok"] and candidate is not store:
            updated = response["result"].get("profile")
            previous = store["characters"].get(response["result"]["character_id"])
            previous_model = previous["settings"].get("model") if previous else None
            updated_model = updated["settings"].get("model") if updated else None
            if (op in {"profile.update", "profile.import", "profile.restore"}
                    and previous_model != updated_model):
                core.fail("model_workflow", "Use model.register, model.set_height or model.refresh "
                          "to change a bound working model")
            if op == "profile.import" and previous is None and updated_model is not None:
                core.fail("model_workflow", "Imported model bindings need a scene setup workflow")
            before_managed = previous is not None and "landmark_space" in previous["settings"]
            after_managed = updated is not None and "landmark_space" in updated["settings"]
            touches_landmarks = (before_managed or after_managed) and (
                op in {"profile.import", "profile.restore"} or (op == "profile.update" and (
                    landmarks.points(previous) != landmarks.points(updated) or
                    previous["settings"].get("landmark_space") != updated["settings"].get("landmark_space") or
                    previous["frame"] != updated["frame"])))
            if touches_landmarks:
                if expected_token is None:
                    core.fail("stale_session", "Read profile and pass expected_scene_token")
                if after_managed:
                    landmarks.preflight(updated, context)
            if op in {"profile.update", "profile.import", "profile.restore"}:
                from . import region_semantics
                if region_semantics.changed_requires_live_guard(previous, updated):
                    if expected_token is None:
                        core.fail("stale_session", "Read profile and pass expected_scene_token")
                    region_semantics.validate_current(updated, context)
            encoded = core.dumps(candidate, core.MAX_STORE_BYTES)
            setattr(context.scene, STORE_PROPERTY, encoded)
            _record_scene_write(context.scene, encoded)
        return response
    except core.StudioError as exc:
        if pending_model_transaction is not None:
            model.rollback_registration(pending_model_transaction)
        return core.error(exc)
    except Exception as exc:
        if pending_model_transaction is not None:
            try:
                model.rollback_registration(pending_model_transaction)
            except Exception:
                pass
        return core.error(core.StudioError("host_error", str(exc)[:512]))
