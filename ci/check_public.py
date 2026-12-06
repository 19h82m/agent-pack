#!/usr/bin/env python3
"""Public-content guard for this repository (it is public): refuses tracked text that names a person or a private
machine, or holds a real-looking token. Checks every tracked file, or the given files. Not a pack file: bootstrap does
not copy ci/ into projects.

Refused anywhere: an e-mail address other than a GitHub noreply, example.com/.org/.net or anthropic.com one; a home
or project path of this machine (/home/<user>/, /Users/<user>/, /proj/git/); the words of an optional local deny list, one
per line, in the untracked file .private-words or the file named by AGENT_PACK_PRIVATE_WORDS (names of people,
projects, hosts that must never appear). Token shapes (GitHub, GitLab, OpenAI-style, AWS keys, private keys) are
refused outside test files, and in test files unless the line says allow-secret or the token is an obvious fake.
Exit 1 with file:line per finding. Standard library only."""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EMAIL = re.compile(r'(?<![\\])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}')
EMAIL_OK = re.compile(r'^git@|@(users\.noreply\.github\.com|example\.(com|org|net)|anthropic\.com|[\w.-]+\.(invalid|test|local|localhost|md|py|ts|tsx|json))$', re.I)
PATHS = re.compile(r'/home/(?!user\b|you\b|me\b|runner\b)[a-z][\w.-]*/|/Users/(?!user\b|you\b|me\b)[A-Za-z][\w.-]*/|/proj/git/')
TOKENS = re.compile(r'gh[pousr]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{20,}|\bsk-[A-Za-z0-9]{20,}|\bAKIA[0-9A-Z]{16}\b'
                    r'|-----BEGIN [A-Z ]*PRIVATE KEY-----')
# Fixtures in the tests use these on purpose: sequential or alphabet runs, never a real token.
FAKE = re.compile(r'0123456789|abcdefghij|ABCDEFGHIJ|MIIE\\n')


def is_test(rel):
    name = Path(rel).name
    return name.startswith('test_') or '.test.' in name or '/tests/' in f'/{rel}'


def deny_words():
    path = Path(os.environ.get('AGENT_PACK_PRIVATE_WORDS') or ROOT / '.private-words')
    if not path.is_file():
        return []
    return [w.strip() for w in path.read_text(encoding='utf-8').splitlines() if w.strip() and not w.startswith('#')]


def findings(rel, text, words):
    out = []
    word_res = [re.compile(rf'(?<![\w-]){re.escape(w)}(?![\w-])', re.I) for w in words]
    for number, line in enumerate(text.splitlines(), 1):
        for match in EMAIL.finditer(line):
            address = match.group(0)
            if not EMAIL_OK.search(address) and not re.search(r'[:/]{2}|^git@', line[max(0, match.start() - 12):match.start() + 1]):
                out.append(f'{rel}:{number}: e-mail address {address}')
        if PATHS.search(line):
            out.append(f'{rel}:{number}: path of a private machine')
        for match in TOKENS.finditer(line):
            if is_test(rel) and ('allow-secret' in line or FAKE.search(line)):
                continue
            out.append(f'{rel}:{number}: token-shaped value')
        for word, word_re in zip(words, word_res):
            if word_re.search(line):
                out.append(f'{rel}:{number}: private word "{word}"')
    return out


def tracked():
    done = subprocess.run(['git', 'ls-files', '-z'], cwd=ROOT, capture_output=True, check=True)
    return [p for p in done.stdout.decode().split('\0') if p]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('files', nargs='*', help='files to check (default: every tracked file)')
    args = parser.parse_args(argv)
    words = deny_words()
    problems = []
    for rel in args.files or tracked():
        if rel in ('ci/check_public.py', 'ci/test_check_public.py'):
            continue  # they describe the patterns
        path = ROOT / rel
        if not path.is_file() or path.is_symlink():
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except (UnicodeDecodeError, OSError):
            continue
        problems += findings(rel, text, words)
    for problem in problems:
        print(problem)
    print(f'public check: {len(problems)} finding(s)' + ('' if words else ' (no local deny list)'))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
