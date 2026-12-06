"""Validate that cross_check.fleet_mirror and run_progress.py match plugins/fleet-board/schemas/runs.schema.json."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'scripts'))

import cross_check  # noqa: E402
import run_progress  # noqa: E402

SCHEMA_PATH = ROOT / 'plugins/fleet-board/schemas/runs.schema.json'


def _check_type(value, expected):
    types = expected if isinstance(expected, list) else [expected]
    for kind in types:
        if kind == 'null' and value is None:
            return True
        if kind == 'string' and isinstance(value, str):
            return True
        if kind == 'integer' and isinstance(value, int) and not isinstance(value, bool):
            return True
        if kind == 'array' and isinstance(value, list):
            return True
        if kind == 'object' and isinstance(value, dict):
            return True
    return False


def validate(instance, schema, defs, path='$'):
    """Minimal stdlib validator for the JSON Schema subset used by runs.schema.json."""
    if '$ref' in schema:
        name = schema['$ref'].split('/')[-1]
        return validate(instance, defs[name], defs, path)
    if 'oneOf' in schema:
        matches = [validate(instance, branch, defs, path) for branch in schema['oneOf']]
        if sum(not errs for errs in matches) != 1:
            return [f'{path}: must match exactly one schema branch ({matches})']
        return []
    if 'not' in schema:
        return [f'{path}: forbidden field present']
    errors = []
    if 'type' in schema and not _check_type(instance, schema['type']):
        return [f'{path}: expected {schema["type"]}, got {type(instance).__name__}']
    if 'enum' in schema and instance not in schema['enum']:
        errors.append(f'{path}: {instance!r} not in {schema["enum"]}')
    if 'minLength' in schema and isinstance(instance, str) and len(instance) < schema['minLength']:
        errors.append(f'{path}: string shorter than {schema["minLength"]}')
    if 'minimum' in schema and isinstance(instance, int) and instance < schema['minimum']:
        errors.append(f'{path}: {instance} < {schema["minimum"]}')
    if isinstance(instance, dict):
        for req in schema.get('required', []):
            if req not in instance:
                errors.append(f'{path}: missing required key {req!r}')
        props = schema.get('properties', {})
        for key, val in instance.items():
            if key in props:
                errors += validate(val, props[key], defs, f'{path}.{key}')
            elif isinstance(schema.get('additionalProperties'), dict):
                errors += validate(val, schema['additionalProperties'], defs, f'{path}.{key}')
    if isinstance(instance, list) and 'items' in schema:
        for i, item in enumerate(instance):
            errors += validate(item, schema['items'], defs, f'{path}[{i}]')
    return errors


class RunsSchemaTests(unittest.TestCase):
    def setUp(self):
        self.schema = json.loads(SCHEMA_PATH.read_text(encoding='utf-8'))
        self.defs = self.schema['$defs']

    def test_cross_check_fleet_mirror_matches_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            fleet = Path(tmp) / 'fleet'
            folder = Path(tmp) / 'myapp/reports/cross-check/2026-12-06-review'
            folder.mkdir(parents=True)
            status = {
                'run': '2026-12-06-review',
                'status': 'running',
                'agents': ['claude', 'codex'],
                'second': 'codex',
                'task': 'Check API auth',
                'rounds': 2,
                'current_round': 1,
                'completed_round': 0,
                'created': '2026-12-06T10:00:00+00:00',
                'pid': 12345,
                'pid_started': 987654,
                'error': None,
                'waiting': {'codex': '11:00'},
                'activity': {'claude': 'reading files'},
            }
            with patch.dict(os.environ, {'FLEET_HOME': str(fleet)}):
                cross_check.fleet_mirror(folder, status)
            mirror = next((fleet / 'runs').glob('*.json'))
            record = json.loads(mirror.read_text(encoding='utf-8'))
            self.assertEqual(validate(record, self.schema, self.defs), [])

    def test_run_progress_output_matches_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            fleet = Path(tmp) / 'fleet'
            with patch.dict(os.environ, {'FLEET_HOME': str(fleet)}):
                run_progress.main(['start', '--kind', 'parallel-queue', '--project', 'myapp',
                                   '--title', 'Refactor', '--total', '3', '--run', 'r1'])
                run_progress.main(['line', '--run', 'r1', 'A', '--title', 'core'])
                run_progress.main(['task', '--run', 'r1', 'T-1', '--status', 'running', '--line', 'A', '--title', 'Step 1'])
                run_progress.main(['review', '--run', 'r1', 'T-1', 'done', '--findings', '0'])
                run_progress.main(['finish', '--run', 'r1'])
            record = json.loads((fleet / 'runs/r1.json').read_text(encoding='utf-8'))
            self.assertEqual(validate(record, self.schema, self.defs), [])

    def test_invalid_records_are_rejected(self):
        self.assertNotEqual(validate({'kind': 'unknown', 'run': 'x'}, self.schema, self.defs), [])
        self.assertNotEqual(validate({'run': 'x', 'status': 'bogus'}, self.schema, self.defs), [])


if __name__ == '__main__':
    unittest.main()
