"""Portable tests for cross-model shared skills; no Blender process required."""
import tempfile
import unittest
from pathlib import Path

from experiments.bridge_skill_lab import SkillError, SkillStore

DIGEST = 'a' * 64


def card():
    return {'id': 'uv.basic_unwrap', 'version': '1.0.0', 'title': 'Basic UV unwrap',
            'tools': ['scene.inspect', 'uv.unwrap.preview'],
            'steps': [{'tool': 'scene.inspect', 'arguments': {}},
                      {'tool': 'uv.unwrap.preview', 'arguments': {'strategy': 'smart'}}],
            'tests': ['case_sphere', 'case_cloth'],
            'sources': ['Blender 5.2 manual, UV Unwrapping']}


class SkillLabTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = SkillStore(Path(self.tmp.name) / 'skills.sqlite')
        self.addCleanup(lambda: self.db.close())

    def test_cross_agent_shared_skill_after_independent_verification(self):
        c = card()
        self.db.propose('claude.agent', c)
        self.assertEqual(self.db.available(c['tools']), [])
        one = self.db.practice('claude.agent', 'Claude', c['id'], c['version'],
                               'case_sphere', True, DIGEST)
        with self.assertRaises(SkillError):
            self.db.verify_case(one['attempt_id'], 'claude.agent', True, DIGEST)
        self.db.verify_case(one['attempt_id'], 'checker.geometry', True, DIGEST)
        with self.assertRaises(SkillError):
            self.db.promote(c['id'], c['version'])
        two = self.db.practice('deepseek.agent', 'DeepSeek', c['id'], c['version'],
                               'case_cloth', False, DIGEST)
        with self.assertRaises(SkillError):
            self.db.verify_case(two['attempt_id'], 'claude.agent', True, DIGEST)
        self.db.verify_case(two['attempt_id'], 'checker.geometry', False, DIGEST)
        with self.assertRaises(SkillError):
            self.db.promote(c['id'], c['version'])
        three = self.db.practice('gpt.agent', 'GPT', c['id'], c['version'],
                                 'case_cloth', True, DIGEST)
        self.db.verify_case(three['attempt_id'], 'checker.geometry', True, DIGEST)
        self.db.promote(c['id'], c['version'])
        self.assertEqual(self.db.available(c['tools'])[0]['id'], c['id'])
        self.assertEqual(self.db.available(['scene.inspect']), [])
        self.assertEqual(self.db.progress('deepseek.agent')[0]['verified_passes'], 0)
        self.assertEqual(self.db.progress('claude.agent')[0]['verified_passes'], 1)
        self.assertEqual(self.db.progress('qwen.agent'), [])

    def test_rejects_arbitrary_code_steps_unknown_tools_and_duplicate_tests(self):
        c = card()
        c['steps'] = [{'tool': 'exec', 'arguments': {'code': 'import os'}}]
        with self.assertRaises(SkillError):
            self.db.propose('claude.agent', c)
        c = card()
        c['steps'][0]['code'] = 'print(123)'
        with self.assertRaises(SkillError):
            self.db.propose('claude.agent', c)
        c = card()
        c['tests'] = ['case_sphere'] * 2
        with self.assertRaises(SkillError):
            self.db.propose('claude.agent', c)

    def test_agent_success_claim_does_not_certify_skill(self):
        c = card()
        self.db.propose('claude.agent', c)
        self.db.practice('claude.agent', 'Claude', c['id'], c['version'],
                         'case_sphere', True, DIGEST)
        with self.assertRaises(SkillError):
            self.db.promote(c['id'], c['version'])
        self.assertEqual(self.db.progress('claude.agent')[0]['verified_passes'], 0)

    def test_sqlite_persistence_and_unique_versions(self):
        c = card()
        self.db.propose('gpt.agent', c)
        self.db.close()
        self.db = SkillStore(Path(self.tmp.name) / 'skills.sqlite')
        with self.assertRaises(SkillError):
            self.db.propose('deepseek.agent', c)
        self.assertEqual(self.db.available(c['tools']), [])

    def test_refuse_invalid_versions_and_non_json_values(self):
        c = card()
        c['version'] = 'oops invalid version'
        with self.assertRaises(SkillError):
            self.db.propose('gpt.agent', c)
        c = card()
        c['steps'][1]['arguments']['bad'] = float('nan')
        with self.assertRaises(SkillError):
            self.db.propose('gpt.agent', c)


if __name__ == '__main__':
    unittest.main()
