"""check_public: what the public-content guard refuses and what it lets through."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import check_public as cp

# Built from parts so that this file holds no token shape, address or private path itself.
TAIL = 'Zx9Qw7Er5Ty3Ui1Op8As6Df4Gh2Jk' * 2
HOME = '/ho' + 'me/'


class CheckPublicTests(unittest.TestCase):
    def check(self, line, rel='docs/x.md', words=()):
        return cp.findings(rel, line, list(words))

    def test_personal_email_is_refused_noreply_and_examples_pass(self):
        self.assertTrue(self.check('mail jane.doe@gmail' + '.com'))
        for ok in ('1+u@users.noreply.github.com', 'a@example.com', 'a@mail.example.org', 'noreply@anthropic.com',
                   'noreply@github.com', 'a@host.invalid', 'a@host.test', 'a@host.localhost',
                   'Mail me@AGENTS' + '.md or see @AGENTS.md.bak.', '```\\n@AGENTS.md\\n```'):
            self.assertEqual(self.check(ok), [], ok)

    def test_only_the_md_py_and_local_lookalikes_of_the_repo_pass(self):
        for bad in ('a@notes' + '.md', 'a@tool' + '.py', 'a@box' + '.local', 'you@AGENTS' + '.md'):
            self.assertTrue(self.check(bad), bad)

    def test_an_address_right_after_a_scheme_is_a_url_not_an_email(self):
        self.assertEqual(self.check('https://' + 'jane@corp' + '.io/x'), [])
        found = self.check('ssh://git:' + 'jane@corp' + '.io/x')
        self.assertEqual([f for f in found if 'e-mail' in f], [])  # a credential in a URL, refused as a token

    def test_a_comment_or_a_double_colon_before_an_address_does_not_hide_it(self):
        self.assertTrue(self.check('// ' + 'jane@corp' + '.io'))
        self.assertTrue(self.check('Contact:: ' + 'jane@corp' + '.io'))
        self.assertTrue(self.check('a\\n' + 'bob@corp' + '.io'))

    def test_git_remotes_pass_only_for_the_known_hosts(self):
        for host in ('github.com', 'gitlab.com', 'bitbucket.org'):
            self.assertEqual(self.check(f'git@{host}:owner/repo.git'), [], host)
        self.assertEqual(self.check("ok('origin\\tgit@github.com:me/app.git')"), [])
        self.assertTrue(self.check('git@' + 'corp.io:owner/repo.git'))

    def test_private_paths_are_refused_generic_ones_pass(self):
        for bad in (HOME + 'alice/work', HOME + 'Alice', HOME + 'alice', HOME + 'username/x', '/Use' + 'rs/Bob',
                    '/pro' + 'j/git/app', '/pro' + 'j/data/x', '~/.claude/projects/-ho' + 'me-alice-app',
                    '~/.claude/projects/-pro' + 'j-git-app'):
            self.assertTrue(self.check(bad), bad)
        for ok in ('~/.claude/projects and /home/user/x', '/home/you', '/home/me/', '/home/runner/work',
                   '/Users/me/x', 'cmd --home-dir x', '/work/app/a.py'):
            self.assertEqual(self.check(ok), [], ok)

    def test_tokens_are_refused_except_obvious_fakes_in_tests(self):
        real = 'ghp_' + TAIL
        self.assertTrue(self.check(f'token {real}'))
        self.assertTrue(self.check(f'token {real}', rel='scripts/test_x.py'))
        self.assertEqual(self.check('token ghp_' + '0123456789abcdefghij0123456789', rel='scripts/test_x.py'), [])
        self.assertTrue(self.check('token ghp_' + '0123456789abcdefghij0123456789', rel='docs/x.md'))
        self.assertEqual(self.check(f'token {real}  # allow-' + 'secret', rel='scripts/test_x.py'), [])

    def test_a_fake_elsewhere_on_the_line_does_not_excuse_a_real_token(self):
        line = 'ghp_' + TAIL + ' and 0123456789'
        self.assertTrue(self.check(line, rel='scripts/test_x.py'))

    def test_the_token_shapes_of_redact_are_refused(self):
        for token in ('sk-' + 'ant-' + TAIL, 'sk-' + 'proj-' + TAIL, 'github_' + 'pat_' + TAIL, 'xox' + 'b-' + TAIL,
                      'hf' + '_' + TAIL, 'npm' + '_' + TAIL[:36], 'AI' + 'za' + TAIL[:35], 'gl' + 'dt-' + TAIL,
                      'gl' + 'rt-' + TAIL, 'ey' + 'JhbGciOiJIUzI1.ey' + 'JzdWIiOiIxMjM0.SflKxwRJSMeKKF2Q',
                      'postgres://' + 'app:pw' + '@db/app'):
            self.assertTrue(self.check(f'value {token}'), token)

    def test_placeholder_passwords_in_urls_pass(self):
        for ok in ('scheme://user:password@host', 'postgresql://app:***@host', 'x://u:[REDACTED]@h',
                   'x://u:<password>@h', 'x://u:$DB_PASS@h'):
            self.assertEqual(self.check(ok), [], ok)

    def test_local_deny_words_match_case_blind_also_inside_hyphen_and_underscore_names(self):
        self.assertTrue(self.check('the Acme project', words=['acme']))
        for name in ('acme-prod', 'acme_ro', '-pro' + 'j-git-acme'):
            self.assertTrue(any('private word' in f for f in self.check(name, words=['acme'])), name)
        self.assertEqual(self.check('acmesoft', words=['acme']), [])

    def run_main(self, files, *args):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel, text in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text)
            (root / 'words').write_text('acme\n')
            with patch.object(cp, 'ROOT', root), patch.dict(os.environ, {'AGENT_PACK_PRIVATE_WORDS': str(root / 'words')}), \
                    patch('builtins.print') as printed:
                code = cp.main([*args, *files])
            return code, [call.args[0] for call in printed.call_args_list]

    def test_the_guard_files_are_checked_for_paths_and_deny_words_but_not_their_patterns(self):
        code, _ = self.run_main({'ci/check_public.py': "X = re.compile(r'/pro' 'j/')  # pattern\n"
                                                       "EMAIL_OK = 'a@b.io sk-" + TAIL + "'\n"})
        self.assertEqual(code, 0)
        self.assertEqual(self.run_main({'ci/check_public.py': 'see ' + HOME + 'alice\n'})[0], 1)
        self.assertEqual(self.run_main({'ci/test_check_public.py': 'ask Acme\n'})[0], 1)

    def test_tracked_file_names_are_checked_against_the_deny_list(self):
        code, printed = self.run_main({'docs/acme-notes.md': 'clean\n'})
        self.assertEqual(code, 1)
        self.assertIn('file name', printed[0])


    def test_hide_words_names_the_list_line_not_the_word(self):
        # CI logs of a public repository are public: the deny list comes from a secret and must not be printed.
        files = {'docs/acme-notes.md': 'ask Acme\n'}
        code, printed = self.run_main(files, '--hide-words')
        self.assertEqual(code, 1)
        self.assertFalse([line for line in printed if 'acme' in line.lower()], printed)   # the file name too
        self.assertTrue(any('private word #1 of the list' in line for line in printed), printed)
        self.assertTrue(any(line.startswith('docs/<#1>-notes.md:1:') for line in printed), printed)
        self.assertTrue(any('private word "acme"' in line for line in self.run_main(files)[1]))


    def test_hide_words_masks_overlapping_words_from_the_original_text(self):
        self.assertEqual(cp.hidden('docs/north-ridge-labs.md: north-ridge, ridge-labs', ['north-ridge', 'ridge-labs']),
                         'docs/<#1,#2>.md: <#1>, <#2>')
        self.assertEqual(cp.hidden('docs/red-red-red.md', ['red-red']), 'docs/<#1>.md')


if __name__ == '__main__':
    unittest.main()
