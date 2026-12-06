"""check_public: what the public-content guard refuses and what it lets through."""
import unittest

import check_public as cp


class CheckPublicTests(unittest.TestCase):
    def check(self, line, rel='docs/x.md', words=()):
        return cp.findings(rel, line, list(words))

    def test_personal_email_is_refused_noreply_and_examples_pass(self):
        self.assertTrue(self.check('mail jane.doe@gmail' + '.com'))
        for ok in ('1+u@users.noreply.github.com', 'a@example.com', 'noreply@anthropic.com'):
            self.assertEqual(self.check(ok), [])

    def test_url_credentials_and_git_remotes_are_not_emails(self):
        self.assertEqual(self.check('git@github.com:owner/repo.git'), [])

    def test_private_paths_are_refused_generic_ones_pass(self):
        self.assertTrue(self.check('cd /home/' + 'alice/work'))
        self.assertTrue(self.check('cd /pro' + 'j/git/app'))
        self.assertEqual(self.check('~/.claude/projects and /home/user/x'), [])

    def test_tokens_are_refused_except_obvious_fakes_in_tests(self):
        real = 'ghp_' + 'Zx9Qw7Er5Ty3Ui1Op8As6Df4Gh2Jk'
        self.assertTrue(self.check(f'token {real}'))
        self.assertTrue(self.check(f'token {real}', rel='scripts/test_x.py'))
        self.assertEqual(self.check('token ghp_' + '0123456789abcdefghij0123456789', rel='scripts/test_x.py'), [])
        self.assertTrue(self.check('token ghp_' + '0123456789abcdefghij0123456789', rel='docs/x.md'))

    def test_local_deny_words_match_whole_words_case_blind(self):
        self.assertTrue(self.check('the Acme project', words=['acme']))
        self.assertEqual(self.check('acmesoft', words=['acme']), [])


if __name__ == '__main__':
    unittest.main()
