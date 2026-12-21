"""scripts/size_budget.py: the code-size budget on a temp git repository."""
import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

import size_budget as sb


class SizeBudgetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.email', 'a@b.c')
        self.git('config', 'user.name', 'n')
        self.write('keep.py', ''.join(f'{i}\n' for i in range(50)))
        self.commit('base')
        self.git('checkout', '-q', '-b', 'feat')

    def git(self, *args):
        subprocess.run(['git', *args], cwd=self.repo, check=True, capture_output=True)

    def write(self, rel, text, binary=False):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if binary else text.encode())

    def commit(self, msg):
        self.git('add', '-A')
        self.git('commit', '-q', '-m', msg)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sb.main(['--root', str(self.repo), '--base', 'main', *args])
        return code, out.getvalue(), err.getvalue()

    def lines(self, n):
        return ''.join('x\n' for _ in range(n))

    def test_under_budget_passes(self):
        self.write('a.py', self.lines(10))
        self.commit('a')
        code, out, _ = self.run_main('--max-lines', '10')
        self.assertEqual(code, 0)
        self.assertIn('10 counted lines', out)

    def test_over_budget_fails_and_names_total(self):
        self.write('a.py', self.lines(11))
        self.commit('a')
        code, _, err = self.run_main('--max-lines', '10')
        self.assertEqual(code, 1)
        self.assertIn('11 counted lines', err)

    def test_trailer_allows_and_prints_reason(self):
        self.write('a.py', self.lines(30))
        self.commit('a\n\nSize-Budget: new parser needs it')
        code, out, _ = self.run_main('--max-lines', '10')
        self.assertEqual(code, 0)
        self.assertIn('new parser needs it', out)

    def test_excluded_paths_not_counted(self):
        for rel in ('tests/x.py', 'test_y.py', 'pkg/z.spec.ts', 'docs/a.txt', 'README.md', 'uv.lock', 'package-lock.json',
                    '.claude/agents/ap-x.md', 'opencode.json'):
            self.write(rel, self.lines(100))
        self.commit('noise')
        code, out, _ = self.run_main('--max-lines', '0')
        self.assertEqual(code, 0, out)
        self.assertIn('0 counted lines', out)

    def test_own_native_agent_config_is_counted(self):
        for rel in ('.codex/prompts/own.txt', '.claude/agents/notes.txt'):
            self.write(rel, self.lines(3))
        self.write('.codex/config.toml', self.lines(50))
        self.commit('native')
        self.assertIn('6 counted lines', self.run_main('--max-lines', '100')[1])

    def test_name_patterns_match_basename_only(self):
        for rel in ('test_helpers/parser.py', 'pkg/test_helpers/parser.py'):
            self.write(rel, self.lines(4))
        self.commit('prod')
        self.assertIn('8 counted lines', self.run_main('--max-lines', '100')[1])

    def test_directory_and_name_exclusions(self):
        for rel in ('tests/x.py', 'a/tests/x.py', '__tests__/x.js', 'src/__tests__/x.js', 'foo_test.go', 'README.md'):
            self.write(rel, self.lines(9))
        self.commit('noise')
        self.assertIn('0 counted lines', self.run_main('--max-lines', '100')[1])

    def test_failing_git_exits_2_with_error(self):
        self.write('a.py', self.lines(3))
        self.commit('a')
        real = sb.git

        def fail(root, *args):
            done = real(root, *args)
            if args[0] == 'diff':
                return subprocess.CompletedProcess(args, 128, '', 'fatal: bad object')
            return done
        sb.git = fail
        self.addCleanup(setattr, sb, 'git', real)
        code, out, err = self.run_main('--max-lines', '10')
        self.assertEqual(code, 2)
        self.assertIn('bad object', err)
        self.assertEqual(out, '')

    def test_extra_exclude(self):
        self.write('gen/a.py', self.lines(20))
        self.commit('gen')
        self.assertEqual(self.run_main('--max-lines', '5')[0], 1)
        self.assertEqual(self.run_main('--max-lines', '5', '--exclude', 'gen/*')[0], 0)

    def test_removed_lines_offset_added(self):
        self.write('keep.py', self.lines(20))  # 50 lines become 20: -30
        self.write('a.py', self.lines(35))
        self.commit('swap')
        code, out, _ = self.run_main('--max-lines', '5')
        self.assertEqual(code, 0)
        self.assertIn('5 counted lines', out)

    def test_binary_file_does_not_crash(self):
        self.write('img.bin', b'\0\1\2\0' * 100, binary=True)
        self.write('a.py', self.lines(3))
        self.commit('bin')
        code, out, _ = self.run_main('--max-lines', '3')
        self.assertEqual(code, 0)
        self.assertIn('3 counted lines', out)


if __name__ == '__main__':
    unittest.main()
