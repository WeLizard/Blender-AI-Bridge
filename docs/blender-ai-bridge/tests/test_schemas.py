"""Validate BAIB contract examples and critical safety invariants; not a Blender host test."""
import json
import pathlib
import unittest
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import ValidationError

ROOT = pathlib.Path(__file__).resolve().parents[1]


def validate(schema_name, payload):
    schema = json.loads((ROOT/'contracts'/schema_name).read_text(encoding='utf-8'))
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(payload)


class ContractTests(unittest.TestCase):
    def test_example_files_validate(self):
        mappings = {'read.inspect.json':'command.v1.schema.json',
                    'candidate.uv.json':'command.v1.schema.json',
                    'capability.uv.json':'capability.v1.schema.json',
                    'result.inspect.json':'result.v1.schema.json',
                    'skill.uv.experimental.json':'skill.v1.schema.json',
                    'handoff.claude.deepseek.json':'handoff.v1.schema.json'}
        for example, schema in mappings.items():
            with self.subTest(example=example):
                validate(schema,json.loads((ROOT/'examples'/example).read_text(encoding='utf-8')))

    def test_candidate_requires_lease_and_revision(self):
        candidate=json.loads((ROOT/'examples/candidate.uv.json').read_text(encoding='utf-8'))
        for missing in ('lease_id','expected_revision','scene_ref'):
            with self.subTest(missing=missing):
                payload=dict(candidate);payload.pop(missing)
                with self.assertRaises(ValidationError):validate('command.v1.schema.json',payload)

    def test_commit_requires_approval(self):
        p=json.loads((ROOT/'examples/candidate.uv.json').read_text(encoding='utf-8'))
        p['mode']='commit'
        with self.assertRaises(ValidationError):validate('command.v1.schema.json',p)
        p['approval_token']='owner-approved-opaque-token';validate('command.v1.schema.json',p)

    def test_unverified_skill_cannot_self_certify(self):
        p=json.loads((ROOT/'examples/skill.uv.experimental.json').read_text(encoding='utf-8'))
        p['status']='verified'
        with self.assertRaises(ValidationError):validate('skill.v1.schema.json',p)
        p['reviewer_id']='human-owner'; p['run_ids']=[
           '1e0b3580-6375-4dad-bd42-8516f059bb54',
           'b18df2b3-5d95-4cf0-8d92-4b30e10fa319',
           'e9c184b0-a58d-4bad-801e-bb8465947e01']
        validate('skill.v1.schema.json',p)

    def test_handoff_never_transfers_lease(self):
        p=json.loads((ROOT/'examples/handoff.claude.deepseek.json').read_text(encoding='utf-8'))
        p['lease_transferred']=True
        with self.assertRaises(ValidationError):validate('handoff.v1.schema.json',p)


if __name__=='__main__':unittest.main()
