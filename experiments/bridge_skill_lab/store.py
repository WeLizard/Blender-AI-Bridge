"""Experimental persistent shared skills for model-neutral AI agents.

No execution, Blender API access, authorization, or model fine-tuning.
Do not expose verify_case/promote as agent tools. This store is NOT a sandbox.
"""
import json
import re
import sqlite3
import time
import uuid

_SKILL = re.compile(r'^[a-z][a-z0-9_.-]{2,79}$')
_TOOL = re.compile(r'^[a-z][a-z0-9_.-]{2,99}$')
_IDENT = re.compile(r'^[A-Za-z0-9_.:@/-]{1,128}$')
_MAX_PAYLOAD = 64 * 1024


class SkillError(ValueError):
    pass


def _identifier(value, pattern, label):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise SkillError(f'Invalid {label}')
    return value


def _json(value):
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                             allow_nan=False, separators=(',', ':'))
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise SkillError('Invalid JSON data') from exc
    if len(encoded.encode('utf-8')) > _MAX_PAYLOAD:
        raise SkillError('Skill payload exceeds 64 KiB')
    return encoded


def _validate_card(card):
    if not isinstance(card, dict) or set(card) != {
        'id', 'version', 'title', 'tools', 'steps', 'tests', 'sources'}:
        raise SkillError('Skill must include exactly id/version/title/tools/steps/tests/sources')
    _identifier(card['id'], _SKILL, 'skill id')
    _identifier(card['version'], _IDENT, 'version')
    if not isinstance(card['title'], str) or not 3 <= len(card['title']) <= 160:
        raise SkillError('Invalid title')
    tools, steps, tests, sources = (card[key] for key in ('tools', 'steps', 'tests', 'sources'))
    if not isinstance(tools, list) or not tools or len(tools) > 32:
        raise SkillError('Invalid required tool list')
    if any(not isinstance(t, str) or not _TOOL.fullmatch(t) for t in tools) or len(set(tools)) != len(tools):
        raise SkillError('Invalid or repeated tool id')
    if not isinstance(steps, list) or not 1 <= len(steps) <= 64:
        raise SkillError('Invalid step list')
    for step in steps:
        if not isinstance(step, dict) or set(step) != {'tool', 'arguments'}:
            raise SkillError('Only typed tool+arguments steps are permitted')
        if step['tool'] not in tools or not isinstance(step['arguments'], dict):
            raise SkillError('Step references an undeclared tool or invalid arguments')
        # Trusted gateway validates the actual tool schema and permissions.
        _json(step['arguments'])
    if not isinstance(tests, list) or not tests or len(tests) > 32:
        raise SkillError('At least one independent test is required')
    if any(not isinstance(t, str) or not _IDENT.fullmatch(t) for t in tests) or len(set(tests)) != len(tests):
        raise SkillError('Invalid or duplicate test id')
    if not isinstance(sources, list) or len(sources) > 32 or any(not isinstance(s, str) or len(s) > 512 for s in sources):
        raise SkillError('Invalid sources')
    return _json(card)


class SkillStore:
    """SQLite proposals, attempts and host-certified recipes.

    Agent identifiers are labels, NOT credentials. The hosting service must
    enforce access rights and reserve verification/promotion to trusted code.
    """
    def __init__(self, path):
        self.db = sqlite3.connect(str(path), timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS skills (
                skill_id TEXT NOT NULL, version TEXT NOT NULL,
                author TEXT NOT NULL, card TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'proposed',
                PRIMARY KEY (skill_id, version));
            CREATE TABLE IF NOT EXISTS attempts (
                attempt_id TEXT PRIMARY KEY, skill_id TEXT NOT NULL,
                version TEXT NOT NULL, agent_id TEXT NOT NULL,
                model_label TEXT NOT NULL, case_id TEXT NOT NULL,
                claimed_success INTEGER NOT NULL, trace_sha256 TEXT NOT NULL,
                created_at REAL NOT NULL,
                FOREIGN KEY (skill_id, version) REFERENCES skills(skill_id, version));
            CREATE TABLE IF NOT EXISTS verifications (
                attempt_id TEXT PRIMARY KEY, verifier_id TEXT NOT NULL,
                passed INTEGER NOT NULL, evidence_sha256 TEXT NOT NULL,
                FOREIGN KEY (attempt_id) REFERENCES attempts(attempt_id));
        ''')

    def close(self):
        self.db.close()

    def propose(self, agent_id, card):
        _identifier(agent_id, _IDENT, 'agent id')
        serialized = _validate_card(card)
        with self.db:
            try:
                self.db.execute('INSERT INTO skills(skill_id,version,author,card) VALUES(?,?,?,?)',
                                (card['id'], card['version'], agent_id, serialized))
            except sqlite3.IntegrityError as exc:
                raise SkillError('Skill version exists; submit a new version') from exc
        return {'id': card['id'], 'version': card['version'], 'status': 'proposed'}

    def practice(self, agent_id, model_label, skill_id, version, case_id, claimed_success, trace_sha256):
        """Persist an agent's claimed outcome, never silently certify it."""
        for name, value in (('agent id', agent_id), ('model label', model_label),
                            ('skill id', skill_id), ('version', version), ('case id', case_id)):
            _identifier(value, _IDENT, name)
        if type(claimed_success) is not bool:
            raise SkillError('claimed_success must be bool')
        if not isinstance(trace_sha256, str) or not re.fullmatch('[0-9a-f]{64}', trace_sha256):
            raise SkillError('Invalid trace digest')
        row = self.db.execute('SELECT card FROM skills WHERE skill_id=? AND version=?',
                              (skill_id, version)).fetchone()
        if row is None:
            raise SkillError('Unknown skill version')
        if case_id not in json.loads(row['card'])['tests']:
            raise SkillError('Unknown test case')
        attempt_id = uuid.uuid4().hex
        with self.db:
            self.db.execute('INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?,?)',
                            (attempt_id, skill_id, version, agent_id, model_label,
                             case_id, int(claimed_success), trace_sha256, time.time()))
        return {'attempt_id': attempt_id, 'verified': False}

    def verify_case(self, attempt_id, verifier_id, passed, evidence_sha256):
        """HOST-ONLY after independent testing on a sandbox scene.

        Do NOT register this as an agent tool. The host must authenticate
        verifier identity; the verifier_id string by itself proves nothing.
        """
        _identifier(attempt_id, _IDENT, 'attempt id')
        _identifier(verifier_id, _IDENT, 'verifier id')
        if type(passed) is not bool or not isinstance(evidence_sha256, str) or not re.fullmatch('[0-9a-f]{64}', evidence_sha256):
            raise SkillError('Invalid verifier result')
        attempt = self.db.execute('''SELECT a.agent_id, s.author
            FROM attempts a JOIN skills s USING(skill_id, version)
            WHERE a.attempt_id=?''', (attempt_id,)).fetchone()
        if attempt is None:
            raise SkillError('Unknown attempt')
        if verifier_id in (attempt['agent_id'], attempt['author']):
            raise SkillError('Agent/author cannot verify its own proposed skill')
        with self.db:
            try:
                self.db.execute('INSERT INTO verifications VALUES(?,?,?,?)',
                                (attempt_id, verifier_id, int(passed), evidence_sha256))
            except sqlite3.IntegrityError as exc:
                raise SkillError('Attempt was already verified') from exc

    def promote(self, skill_id, version):
        """HOST-ONLY. All declared tests must have an independent pass.

        Promotion does not execute recipes. The gateway separately verifies
        schemas, tool versions, provenance and permissions before replay.
        """
        row = self.db.execute('SELECT card FROM skills WHERE skill_id=? AND version=?',
                              (skill_id, version)).fetchone()
        if row is None:
            raise SkillError('Unknown skill')
        required = set(json.loads(row['card'])['tests'])
        approved = {r['case_id'] for r in self.db.execute('''
            SELECT a.case_id FROM attempts a JOIN verifications v USING(attempt_id)
            WHERE a.skill_id=? AND a.version=? AND v.passed=1
            ''', (skill_id, version))}
        if not required <= approved:
            raise SkillError('Unverified test cases: ' + ', '.join(sorted(required - approved)))
        with self.db:
            self.db.execute("UPDATE skills SET status='verified' WHERE skill_id=? AND version=?",
                            (skill_id, version))
        return {'id': skill_id, 'version': version, 'status': 'verified'}

    def available(self, tools):
        """Expose only certified recipes whose tool ids are all available."""
        if not isinstance(tools, (list, tuple, set)) or any(not isinstance(x, str) for x in tools):
            raise SkillError('Invalid tool inventory')
        provided = set(tools)
        matches = []
        for row in self.db.execute("SELECT card FROM skills WHERE status='verified' ORDER BY skill_id, version"):
            card = json.loads(row['card'])
            if set(card['tools']) <= provided:
                matches.append(card)
        return matches

    def progress(self, agent_id):
        """Per-agent practice records; no invented model proficiency score."""
        _identifier(agent_id, _IDENT, 'agent id')
        rows = self.db.execute('''
            SELECT a.skill_id, a.version, COUNT(*) attempts,
                   SUM(CASE WHEN v.passed=1 THEN 1 ELSE 0 END) verified_passes
            FROM attempts a LEFT JOIN verifications v USING(attempt_id)
            WHERE a.agent_id=? GROUP BY a.skill_id, a.version ORDER BY a.skill_id, a.version
            ''', (agent_id,)).fetchall()
        return [dict(row) for row in rows]
