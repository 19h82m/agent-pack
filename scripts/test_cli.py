"""agent-pack CLI: strict options for the bootstrap commands, accept-review, check-memory and doctor --json."""
import contextlib
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import bootstrap
import check_memory
import cli
import doctor
import projects
import tidy


class CliTests(unittest.TestCase):
    def call(self, *argv):
        with patch.object(bootstrap, 'bootstrap', return_value=0) as run:
            self.assertEqual(cli.main(list(argv)), 0)
        return run.call_args.kwargs

    def test_a_misspelt_or_unknown_option_stops_before_bootstrap_runs(self):
        for argv in (['upgrade', '.', '--previwe'], ['init', '--dry-run'], ['accept-review'], ['upgrade', 'a', 'b']):
            with self.subTest(argv), patch.object(bootstrap, 'bootstrap') as run, \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                cli.main(argv)
            self.assertEqual(stop.exception.code, 2)
            run.assert_not_called()

    def test_options_reach_bootstrap_in_either_order(self):
        self.assertEqual(self.call('init', '/p', '--preview'), {'target': Path('/p'), 'preview': True})
        self.assertEqual(self.call('init'), {'target': Path('.'), 'preview': False})
        for argv in (['upgrade', '--preview', '/p'], ['upgrade', '/p', '--preview']):
            self.assertEqual(self.call(*argv), {'target': Path('/p'), 'preview': True, 'upgrade': True,
                                                'accept_review': [], 'recover': False})
        self.assertEqual(self.call('upgrade', '--recover', '--accept-review', 'AGENTS.md')['accept_review'], ['AGENTS.md'])
        self.assertEqual(self.call('accept-review', 'AGENTS.md', 'CLAUDE.md', '--target', '/p'),
                         {'target': Path('/p'), 'accept_review': ['AGENTS.md', 'CLAUDE.md']})

    def test_check_memory_reads_the_project_in_the_current_folder(self):
        with patch.object(check_memory, 'main', return_value=0) as run:
            self.assertEqual(cli.main(['check-memory', '--staged']), 0)
        root = Path.cwd()
        self.assertEqual(run.call_args.args[0], ['--root', str(root), '--directory', str(root / 'docs/agent-memory'),
                                                 '--staged'])

    def test_an_unknown_command_names_the_commands(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(['upgrad']), 2)
        self.assertIn('accept-review', err.getvalue())

    def test_projects_passes_its_options(self):
        with patch.object(projects, 'main', return_value=1) as run:
            self.assertEqual(cli.main(['projects', '--dir', '/p', '--json']), 1)
        self.assertEqual(run.call_args.args[0], ['--dir', '/p', '--json'])

    def test_tidy_passes_its_options(self):
        with patch.object(tidy, 'main', return_value=0) as run:
            self.assertEqual(cli.main(['tidy', '--dry-run']), 0)
        self.assertEqual(run.call_args.args[0], ['--dry-run'])

    def test_every_module_the_cli_imports_is_installed(self):
        # uvx installs only pyproject's py-modules; a command whose module is missing there fails on import.
        import re
        import tomllib
        scripts = Path(__file__).resolve().parent
        installed = set(tomllib.loads((scripts.parent / 'pyproject.toml').read_text(encoding='utf-8'))
                        ['tool']['setuptools']['py-modules'])
        local = {path.stem for path in scripts.glob('*.py')}
        seen, todo = set(), ['cli']
        while todo:
            module = todo.pop()
            if module not in seen:
                seen.add(module)
                text = (scripts / f'{module}.py').read_text(encoding='utf-8')
                todo += [a or b for a, b in re.findall(r'^[ ]*(?:from (\w+) import|import (\w+))', text, re.M)
                         if (a or b) in local]
        self.assertIn('tidy', seen)
        self.assertEqual(seen - installed, set())

    def test_doctor_json_prints_every_result_and_keeps_the_exit_code(self):
        results = [('OK', 'sync', 'generated files match'), ('FAIL', 'lock', 'broken')]
        out = io.StringIO()
        with patch.object(doctor, 'checks', return_value=results), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(['doctor', '--root', '/p', '--json']), 1)
        data = json.loads(out.getvalue())
        self.assertEqual(data['version'], 1)
        self.assertEqual(data['root'], str(Path('/p').resolve()))
        self.assertEqual(data['results'], [{'level': 'OK', 'area': 'sync', 'detail': 'generated files match'},
                                           {'level': 'FAIL', 'area': 'lock', 'detail': 'broken'}])


if __name__ == '__main__':
    unittest.main()
