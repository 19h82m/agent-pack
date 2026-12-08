"""check_changelog: a branch that changes pack code also changes the changelog, or says why not."""
import subprocess
import tempfile
import unittest
from pathlib import Path

import check_changelog as cc


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True, text=True).stdout


class CheckChangelogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        git(self.root, 'init', '-q', '-b', 'main')
        git(self.root, 'config', 'user.email', 'test@example.com')
        git(self.root, 'config', 'user.name', 'Test')
        self.commit({'README.md': 'x\n', 'docs/agent-pack-changelog.md': '# log\n'}, 'start')
        git(self.root, 'switch', '-q', '-c', 'topic')

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, files, message):
        for rel, text in files.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text)
        git(self.root, 'add', '-A')
        git(self.root, 'commit', '-q', '-m', message)

    def check(self):
        return cc.problems(self.root, 'main', 'HEAD')

    def test_code_without_a_changelog_entry_is_refused(self):
        self.commit({'scripts/tool.py': 'print(1)\n'}, 'feat: tool')
        found = self.check()
        self.assertTrue(found)
        self.assertIn('scripts/tool.py', '\n'.join(found))

    def test_code_with_a_changelog_entry_passes(self):
        self.commit({'scripts/tool.py': 'print(1)\n'}, 'feat: tool')
        self.commit({'docs/agent-pack-changelog.md': '# log\n- tool\n'}, 'docs: changelog')
        self.assertEqual(self.check(), [])

    def test_a_changelog_none_trailer_with_a_reason_passes(self):
        self.commit({'.github/workflows/ci.yml': 'on: push\n'}, 'ci: bump\n\nChangelog: none (CI only)')
        self.assertEqual(self.check(), [])
        git(self.root, 'switch', '-q', '-c', 'bare', 'main')
        self.commit({'scripts/other.py': 'x\n'}, 'feat: other\n\nChangelog: none')
        self.assertTrue(self.check(), 'a bare "Changelog: none" gives no reason')

    def test_docs_and_notes_need_no_entry(self):
        self.commit({'README.md': 'y\n', 'docs/agent-memory/note.md': 'n\n'}, 'docs: words')
        self.assertEqual(self.check(), [])

    def test_an_unknown_base_is_an_error_not_a_pass(self):
        with self.assertRaises(subprocess.CalledProcessError):
            cc.problems(self.root, 'no-such-branch', 'HEAD')


if __name__ == '__main__':
    unittest.main()
