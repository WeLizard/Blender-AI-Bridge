"""Pure face-channel schema and fingerprint contract tests."""
import unittest
import uuid

from rig_studio import core, face_mapping


SOURCE = str(uuid.uuid4())
OTHER = str(uuid.uuid4())
INVENTORY = {
    SOURCE: {"shape_keys": ["Basis", "Blink_L", "Smile", "Ear_L"]},
    OTHER: {"shape_keys": ["Basis", "Whisker_R"]},
}


def mapping(channels):
    return {"schema_version": 1, "vocabulary": "arkit52_v1", "channels": channels}


def target(source_uuid, shape_key_name):
    return {"source_uuid": source_uuid, "shape_key_name": shape_key_name}


class FaceMappingTests(unittest.TestCase):
    def test_arkit_vocabulary_is_exactly_52_unique_official_names(self):
        names = face_mapping.ARKIT52_CHANNELS
        self.assertEqual(len(names), 52)
        self.assertEqual(len(set(names)), 52)
        self.assertIn("eyeBlinkLeft", names)
        self.assertIn("mouthUpperUpRight", names)
        self.assertIn("tongueOut", names)

    def test_mapping_allows_namespaced_custom_channels_and_canonicalizes_order(self):
        value = mapping({
            "custom:rig_studio:ear_left": [target(SOURCE, "Ear_L"), target(OTHER, "Whisker_R")],
            "eyeBlinkLeft": [target(SOURCE, "Blink_L")],
        })
        result = face_mapping.canonical_mapping(value, INVENTORY)
        self.assertEqual(list(result["channels"]), ["custom:rig_studio:ear_left", "eyeBlinkLeft"])
        expected_targets = sorted(
            [target(SOURCE, "Ear_L"), target(OTHER, "Whisker_R")],
            key=lambda row: (row["source_uuid"], row["shape_key_name"]))
        self.assertEqual(result["channels"]["custom:rig_studio:ear_left"], expected_targets)

    def test_fingerprint_is_order_independent_and_changes_with_session_evidence(self):
        a = mapping({
            "eyeBlinkLeft": [target(SOURCE, "Blink_L")],
            "jawOpen": [target(SOURCE, "Smile")],
        })
        b = mapping(dict(reversed(list(a["channels"].items()))))
        args = {"source_evidence": {SOURCE: "a" * 64}, "profile_revision": 4,
                "scene_token": "scene-9"}
        canonical_a, digest_a = face_mapping.plan_fingerprint(a, INVENTORY, **args)
        canonical_b, digest_b = face_mapping.plan_fingerprint(b, INVENTORY, **args)
        self.assertEqual(canonical_a, canonical_b)
        self.assertEqual(digest_a, digest_b)
        self.assertNotEqual(digest_a, face_mapping.plan_fingerprint(
            a, INVENTORY, **{**args, "scene_token": "scene-10"})[1])

    def test_basis_is_never_a_mapping_target(self):
        with self.assertRaises(core.StudioError) as error:
            face_mapping.canonical_mapping(
                mapping({"jawOpen": [target(SOURCE, "Basis")]}),
                INVENTORY)
        self.assertEqual(error.exception.code, "face_basis")

    def test_duplicate_target_is_rejected_even_across_standard_and_custom_channels(self):
        with self.assertRaises(core.StudioError) as error:
            face_mapping.canonical_mapping(mapping({
                "eyeBlinkLeft": [target(SOURCE, "Blink_L")],
                "custom:rig_studio:blink_alias": [target(SOURCE, "Blink_L")],
            }), INVENTORY)
        self.assertEqual(error.exception.code, "face_target_duplicate")

    def test_duplicate_targets_within_one_channel_are_rejected(self):
        with self.assertRaises(core.StudioError) as error:
            face_mapping.canonical_mapping(mapping({
                "jawOpen": [target(SOURCE, "Smile"), target(SOURCE, "Smile")],
            }), INVENTORY)
        self.assertEqual(error.exception.code, "face_target_duplicate")

    def test_unregistered_source_and_missing_key_are_rejected(self):
        with self.assertRaises(core.StudioError) as error:
            face_mapping.canonical_mapping(
                mapping({"jawOpen": [target(str(uuid.uuid4()), "Smile")]}), INVENTORY)
        self.assertEqual(error.exception.code, "face_source_missing")
        with self.assertRaises(core.StudioError) as error:
            face_mapping.canonical_mapping(
                mapping({"jawOpen": [target(OTHER, "Smile")]}),
                INVENTORY)
        self.assertEqual(error.exception.code, "face_key_missing")

    def test_unknown_or_malformed_custom_channels_and_schema_versions_fail(self):
        with self.assertRaises(core.StudioError) as error:
            face_mapping.canonical_mapping(
                mapping({"eyeBlink": [target(SOURCE, "Blink_L")]}),
                INVENTORY)
        self.assertEqual(error.exception.code, "face_mapping")
        with self.assertRaises(core.StudioError) as error:
            face_mapping.canonical_mapping(
                mapping({"custom:Bad namespace:ear": [target(SOURCE, "Ear_L")]}), INVENTORY)
        self.assertEqual(error.exception.code, "face_mapping")

    def test_mapped_channels_require_a_nonempty_target_list_and_string_names(self):
        for targets in ([], target(SOURCE, "Blink_L")):
            with self.subTest(targets=targets), self.assertRaises(core.StudioError) as error:
                face_mapping.canonical_mapping(mapping({"eyeBlinkLeft": targets}), INVENTORY)
            self.assertEqual(error.exception.code, "face_mapping")
        with self.assertRaises(core.StudioError) as error:
            face_mapping.canonical_mapping(mapping({
                3: [target(SOURCE, "Blink_L")],
            }), INVENTORY)
        self.assertEqual(error.exception.code, "face_mapping")

    def test_custom_multi_target_order_is_independent_of_input_order(self):
        forward = mapping({"custom:rig_studio:ear": [
            target(SOURCE, "Ear_L"), target(OTHER, "Whisker_R")],
        })
        reverse = mapping({"custom:rig_studio:ear": [
            target(OTHER, "Whisker_R"), target(SOURCE, "Ear_L")],
        })
        self.assertEqual(face_mapping.canonical_mapping(forward, INVENTORY),
                         face_mapping.canonical_mapping(reverse, INVENTORY))
        value = mapping({})
        value["schema_version"] = 2
        with self.assertRaises(core.StudioError) as error:
            face_mapping.canonical_mapping(value, INVENTORY)
        self.assertEqual(error.exception.code, "face_mapping")


if __name__ == "__main__":
    unittest.main()
