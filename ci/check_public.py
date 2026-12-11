#!/usr/bin/env python3
"""Public-content guard for this repository (it is public): refuses tracked text that names a person or a private
machine, or holds a real-looking token. Checks every tracked file, or the given files. Not a pack file: bootstrap does
not copy ci/ into projects.

Refused anywhere: an e-mail address other than a noreply, example.*, anthropic.com, .invalid, .test or .localhost one
(git@ only for github.com, gitlab.com and bitbucket.org; an address right after scheme:// or scheme://user: is a URL);
a home path of this machine (/home/<user>, /Users/<user>, any user but user, you, me and runner), any path under /proj
and Claude's encoded project folders (-home-…, -proj-…); the words of an optional local deny list, one per line, in the
untracked file .private-words or the file named by AGENT_PACK_PRIVATE_WORDS (names of people, projects, hosts that must
never appear), also inside hyphen or underscore names and in tracked file names. GitHub CI reads the list from the
PRIVATE_WORDS secret and passes --hide-words, which names a word by its line in the list instead of printing it, also where it stands in a
file name or address of a finding. Token shapes (scripts/redact.py's known
tokens and private keys, and credentials in a URL) are refused outside test files, and in test files unless the line
says allow-secret or the token itself is an obvious fake. This file and its test are checked for paths and deny words
only, and their pattern lines (marked "# pattern") not at all. Exit 1 with file:line per finding. Standard library only."""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from redact import KNOWN_TOKEN, PRIVATE_KEY  # noqa: E402

# An address starts after a non-address character; after a backslash only in an escape such as \n or \t.
EMAIL = re.compile(r'(?:(?<=\\[nrt])|(?<![\\\w.%+-]))[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}')
EMAIL_OK = re.compile(r'^git@(github\.com|gitlab\.com|bitbucket\.org)$|^no-?reply@|@users\.noreply\.github\.com$'  # pattern
                      r'|@([\w-]+\.)*example\.[a-z]+$|@anthropic\.com$|\.(invalid|test|localhost)$', re.I)  # pattern
# Fixtures of scripts/test_sync_agents.py: an "@AGENTS.md" import that is not one, not an address.
EMAIL_LITERALS = {'me@AGENTS.md'}  # pattern
URL_BEFORE = re.compile(r'[a-z][a-z0-9+.-]*://[^\s/@]*:?$', re.I)  # pattern
PATHS = re.compile(r'/(?:home|Users)/(?!(?:user|you|me|runner)(?![\w.-]))[A-Za-z][\w.-]*'  # pattern
                   r'|/proj/|(?<![\w-])-(?:home|proj)-[A-Za-z]')  # pattern
# A password in a URL; a placeholder (password, ***, [REDACTED], <...>, $VAR) is not one.
URL_CREDENTIAL = re.compile(r'\b[a-z][a-z0-9+.-]*://[^\s:/@]+:'  # pattern
                            r'(?!(?:password|\*+|\[REDACTED\]|<[^>@]*>|\$\{?\w+\}?)@)[^\s@/]+@', re.I)  # pattern
TOKENS = (KNOWN_TOKEN, PRIVATE_KEY, URL_CREDENTIAL)
# Fixtures in the tests use these on purpose: sequential or alphabet runs, never a real token.
FAKE = re.compile(r'0123456789|abcdefghij|ABCDEFGHIJ|MIIE\\n')  # pattern
SELF = ('ci/check_public.py', 'ci/test_check_public.py')


def is_test(rel):
    name = Path(rel).name
    return name.startswith('test_') or '.test.' in name or '/tests/' in f'/{rel}'


def deny_words():
    path = Path(os.environ.get('AGENT_PACK_PRIVATE_WORDS') or ROOT / '.private-words')
    if not path.is_file():
        return []
    return [w.strip() for w in path.read_text(encoding='utf-8').splitlines() if w.strip() and not w.startswith('#')]


def word_patterns(words):
    """One case-blind pattern per word; a letter or digit next to it makes another word, - and _ do not."""
    return [re.compile(rf'(?<![A-Za-z0-9]){re.escape(w)}(?![A-Za-z0-9])', re.I) for w in words]


def findings(rel, text, words, hide=False):
    out = []
    word_res = word_patterns(words)
    own = rel in SELF
    for number, line in enumerate(text.splitlines(), 1):
        if own and line.rstrip().endswith('# pattern'):
            continue
        if not own:
            for match in EMAIL.finditer(line):
                address = match.group(0)
                if not (EMAIL_OK.search(address) or address in EMAIL_LITERALS
                        or URL_BEFORE.search(line[:match.start()])):
                    out.append(f'{rel}:{number}: e-mail address {address}')
        if PATHS.search(line):
            out.append(f'{rel}:{number}: path of a private machine')
        if not own:
            for pattern in TOKENS:
                for match in pattern.finditer(line):
                    if is_test(rel) and ('allow-secret' in line or FAKE.search(match.group(0))):
                        continue
                    out.append(f'{rel}:{number}: token-shaped value')
        for index, (word, word_re) in enumerate(zip(words, word_res, strict=True), 1):
            if word_re.search(line):
                out.append(f'{rel}:{number}: private word {shown(word, index, hide)}')
    return out


def shown(word, index, hide):
    """The word, or with --hide-words its line in the list: CI logs of a public repository are public."""
    return f'#{index} of the list' if hide else f'"{word}"'


def hidden(text, words):
    """text with every deny word replaced by its line in the list; overlapping words (north-ridge, ridge-labs in
    north-ridge-labs) become one mark naming both, found in the original text so one cannot hide the other."""
    spans = []
    for index, word_re in enumerate(word_patterns(words), 1):
        position = 0   # a search from each match's next character, so a word overlapping itself (red-red-red) shows
        while match := word_re.search(text, position):
            spans.append((match.start(), match.end(), index))
            position = match.start() + 1
    spans.sort()
    merged = []
    for start, end, index in spans:
        if merged and start < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
            merged[-1][2].append(index)
        else:
            merged.append([start, end, [index]])
    for start, end, indexes in reversed(merged):
        text = text[:start] + '<' + ','.join(f'#{i}' for i in sorted(set(indexes))) + '>' + text[end:]
    return text


def name_findings(rel, words, hide=False):
    return [f'{rel}: private word {shown(word, index, hide)} in the file name'
            for index, (word, word_re) in enumerate(zip(words, word_patterns(words), strict=True), 1)
            if word_re.search(rel)]


def tracked():
    done = subprocess.run(['git', 'ls-files', '-z'], cwd=ROOT, capture_output=True, check=True)
    return [p for p in done.stdout.decode().split('\0') if p]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('files', nargs='*', help='files to check (default: every tracked file)')
    parser.add_argument('--hide-words', action='store_true',
                        help='name a deny word by its line in the list, not the word (for public CI logs)')
    args = parser.parse_args(argv)
    words = deny_words()
    problems = []
    for rel in args.files or tracked():
        problems += name_findings(rel, words, args.hide_words)
        path = ROOT / rel
        if not path.is_file() or path.is_symlink():
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except (UnicodeDecodeError, OSError):
            continue
        problems += findings(rel, text, words, args.hide_words)
    if args.hide_words:   # a file name or an address may hold the word too
        problems = [hidden(problem, words) for problem in problems]
    for problem in problems:
        print(problem)
    print(f'public check: {len(problems)} finding(s)' + ('' if words else ' (no local deny list)'))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
