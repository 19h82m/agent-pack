"""projects.py: a status table of the agent-pack projects in a folder that leaves their files unchanged."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import projects


def make_project(folder, name, version='1.0.0', sync='', sync_code=0, memory='', memory_code=0):
    """A project with stub scripts: sync_agents.py --check and check_memory.py print and exit as given."""
    root = folder / name
    (root / 'scripts').mkdir(parents=True)
    (root / 'config').mkdir()
    (root / 'config/agent-pack.version').write_text(version + '\n')
    (root / 'config/agent-pack.lock.json').write_text(json.dumps({'version': 1, 'pack_version': version}))
    (root / 'AGENTS.md').write_text('a' * 4000)
    for script, (out, code) in {'sync_agents.py': (sync, sync_code), 'check_memory.py': (memory, memory_code)}.items():
        (root / 'scripts' / script).write_text(
            f'import sys\nassert sys.argv[1:] == {["--check"] if script == "sync_agents.py" else []!r}\n'
            f'sys.stderr.write({out!r})\nraise SystemExit({code})\n')
    return root


class ProjectsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name).resolve()  # macOS: /var is a link to /private/var
        self.env = patch.dict(os.environ, {'AGENT_PACK_CONTEXT_WINDOW': '100000'})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_finds_only_pack_projects(self):
        make_project(self.folder, 'b')
        make_project(self.folder, 'a')
        (self.folder / 'plain/config').mkdir(parents=True)
        (self.folder / 'notes.txt').write_text('x')
        self.assertEqual([p.name for p in projects.find_projects([self.folder])], ['a', 'b'])

    def test_default_folder_is_the_current_one_or_its_parent_inside_a_project(self):
        root = make_project(self.folder, 'a')
        self.assertEqual(projects.default_dirs(self.folder), [self.folder])
        self.assertEqual(projects.default_dirs(root), [self.folder])

    def test_rows_show_version_sync_memory_and_context(self):
        make_project(self.folder, 'clean')
        make_project(self.folder, 'stale', version='0.99.0', sync='run python3 scripts/sync_agents.py\n', sync_code=1,
                     memory='warning: x.md:1: review overdue\nwarning: y.md:1: Paths glob matches no file\n')
        make_project(self.folder, 'broken', memory='x.md:1: note missing from index\n', memory_code=1)
        rows = {row['project']: row for row in projects.collect([self.folder], pack='1.0.0')}
        self.assertEqual(rows['clean'], {'project': 'clean', 'path': str(self.folder / 'clean'), 'pack': '1.0.0',
                                         'sync': 'ok', 'memory': 'ok', 'context': '1.0 %', 'problem': False})
        self.assertEqual((rows['stale']['pack'], rows['stale']['sync'], rows['stale']['memory']),
                         ('0.99.0 -> 1.0.0', 'DRIFT', '2 warn'))
        self.assertEqual((rows['broken']['memory'], rows['broken']['problem']), ('1 error', True))
        self.assertTrue(rows['stale']['problem'])

    def test_main_prints_a_table_or_json_and_fails_on_a_problem(self):
        make_project(self.folder, 'clean')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(projects.main(['--dir', str(self.folder)]), 0)
        header, row = out.getvalue().splitlines()
        self.assertEqual(header.split(), ['project', 'pack', 'sync', 'memory', 'context'])
        self.assertTrue(row.startswith('clean'))
        make_project(self.folder, 'stale', sync_code=1)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(projects.main(['--dir', str(self.folder), '--json']), 1)
        data = json.loads(out.getvalue())
        self.assertEqual(data['version'], 1)
        self.assertEqual([r['project'] for r in data['projects']], ['clean', 'stale'])
        self.assertEqual(set(data['projects'][0]), {'project', 'path', 'pack', 'sync', 'memory', 'context', 'problem'})

    def test_a_missing_folder_or_no_project_is_said(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(projects.main(['--dir', str(self.folder / 'missing')]), 2)
        self.assertIn('not a folder', err.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(projects.main(['--dir', str(self.folder)]), 0)
        self.assertIn('no agent-pack projects', out.getvalue())


if __name__ == '__main__':
    unittest.main()
