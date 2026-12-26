#!/usr/bin/env python3
"""Validate shared Markdown memory without modifying files."""
import argparse
import json
import re
import subprocess
import sys
from collections.abc import Iterator, Sequence
from datetime import date
from pathlib import Path

from redact import KNOWN_TOKEN, PRIVATE_KEY, redact

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ('Status', 'Created', 'Updated', 'Source')
STATUSES = {'candidate', 'approved', 'deprecated'}
LINK_FIELDS = ('Replaced by', 'Replaces', 'Conflicts with')
# The index and the contract live beside the notes but are not notes.
RESERVED = {'README.md', 'CONTRACT.md'}
# <user-token> and similar placeholders are examples, not credentials.
PLACEHOLDER = re.compile(r'<[^<>\s]+>')
# Marks a deliberate fake credential, such as a test fixture, for --staged.
ALLOW_SECRET = 'allow-secret'

# (line number, text) pairs of a note without its fenced examples.
Lines = list[tuple[int, str]]


def parse_date(value: str) -> date:
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError('expected YYYY-MM-DD')
    return date.fromisoformat(value)


def substantive(value: str) -> bool:
    return bool(value.strip()) and not re.search(r'<[^>]*>|\b(?:TODO|TBD|YYYY-MM-DD)\b', value)


def parse_paths(value: str) -> list[str]:
    """Globs of a Paths line, relative to the repository: comma-separated, each optionally in backticks."""
    globs: list[str] = []
    for item in value.split(','):
        item = item.strip()
        if len(item) > 1 and item[0] == item[-1] == chr(96):
            item = item[1:-1].strip()
        if (not item or item.startswith('/') or '\\' in item or chr(96) in item or re.search(r'[{}\[\]]', item)
                or any(part in ('', '.', '..') for part in item.split('/'))):
            raise ValueError(item)
        globs.append(item)
    return globs


def glob_regex(glob: str) -> re.Pattern[str]:
    """* and ? stay within one path segment; ** spans any number of them."""
    out, index = '', 0
    while index < len(glob):
        if glob.startswith('**/', index):
            out, index = out + '(?:.*/)?', index + 3
        elif glob.startswith('**', index):
            out, index = out + '.*', index + 2
        else:
            out += {'*': '[^/]*', '?': '[^/]'}.get(glob[index], re.escape(glob[index]))
            index += 1
    return re.compile(out)


def matches(globs: Sequence[str], rel: str) -> bool:
    return any(glob_regex(glob).fullmatch(rel) for glob in globs)


def git(root: Path | str, *args: str) -> str | None:
    """Output of a git command in root, or None when it fails."""
    try:
        result = subprocess.run(['git', '-C', str(root), '-c', 'core.quotepath=off', *args],
                                capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def path_changes(root: Path | str, note: str, updated: str, globs: Sequence[str]) -> str | None:
    """A review signal when files in Paths changed after the note was last validated, else None.

    The last validation is the newest commit that set the current Updated line or changed a Validation entry with that
    date, so a second validation on the same day counts. Without one (not committed yet) the note is being validated
    now, so there is nothing to report. git log walks the current branch only, so that commit is
    always part of it; a shallow clone may lack it. A change means "check the note again", not that it is wrong."""
    base = (git(root, 'log', '-n', '1', '--format=%H', '-G', f'^(Updated: {updated}|- {updated}:)', '--', note) or '').strip()
    if not base:
        return None
    specs = [':(glob)' + glob for glob in globs]
    log = git(root, 'log', '--format=%x00%h', '--name-only', f'{base}..HEAD', '--', *specs) or ''
    commits = [chunk.split('\n', 1) for chunk in log.split('\0') if chunk.strip()]
    changed = sorted({name for _, names in commits for name in names.split('\n') if name})
    pending = sorted({line[3:].split(' -> ')[-1] for line in (git(root, 'status', '--porcelain', '--', *specs) or '').splitlines()})
    if not commits and not pending:
        return None

    def names(found: list[str]) -> str:
        return ', '.join(found[:3]) + (f' and {len(found) - 3} more' if len(found) > 3 else '')
    parts = [f'{len(commits)} commits since {base[:7]} changed {names(changed)}'] if commits else []
    parts += [f'uncommitted changes in {names(pending)}'] if pending else []
    return 'files in Paths changed after the note was last validated: ' + '; '.join(parts) + '; check the note again'


def repository_files(root: Path | str) -> list[str] | None:
    """Tracked and untracked, not ignored files under root; None outside Git."""
    try:
        result = subprocess.run(['git', '-C', str(root), 'ls-files', '-co', '--exclude-standard', '-z'],
                                capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return [rel for rel in result.stdout.split('\0') if rel] if result.returncode == 0 else None


def note_metadata(lines: Lines) -> tuple[dict[str, str], dict[str, int], list[tuple[int, str]]]:
    """Metadata between the title and the first section: values and line numbers by field, plus (line, problem)."""
    metadata: dict[str, str] = {}
    locations: dict[str, int] = {}
    problems: list[tuple[int, str]] = []
    for number, line in lines[1:]:
        if line.startswith('## '):
            break
        if not line.strip():
            continue
        match = re.fullmatch(r'(Status|Created|Updated|Source|Review after|Paths|Replaced by|Replaces|Conflicts with):\s*(.*)', line)
        if not match:
            problems.append((number, 'expected metadata before the first section'))
            continue
        key, value = match.groups()
        if key in metadata:
            problems.append((number, f'duplicate {key}'))
        metadata[key] = value
        locations[key] = number
    return metadata, locations, problems


def scoped_notes(directory: Path | str) -> list[tuple[str, str, str, list[str]]]:
    """Current notes (candidate or approved) that name files in Paths, as (file name, title, status, globs).

    Read leniently: a note the checker would reject for other reasons still counts when these fields parse."""
    found: list[tuple[str, str, str, list[str]]] = []
    for path in sorted(Path(directory).glob('*.md')) if Path(directory).is_dir() else []:
        if path.name in RESERVED:
            continue
        try:
            lines = list(prose_lines(path.read_text(encoding='utf-8')))
        except (OSError, UnicodeError):
            continue
        metadata = note_metadata(lines)[0]
        if metadata.get('Status') not in {'candidate', 'approved'} or 'Paths' not in metadata:
            continue
        try:
            globs = parse_paths(metadata['Paths'])
        except ValueError:
            continue
        title = lines[0][1][2:].strip() if lines and lines[0][1].startswith('# ') else path.stem
        found.append((path.name, title, metadata['Status'], globs))
    return found


def secret_lines(path: Path) -> list[int]:
    """Line numbers that scripts/redact.py would mask; fenced blocks count too."""
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return []
    found: list[int] = []
    for number, line in enumerate(text.splitlines(), 1):
        line = PLACEHOLDER.sub('', line)
        if redact(line) != line:
            found.append(number)
    return found


def staged_secrets(root: Path | str) -> list[tuple[str, int]] | None:
    """(path, line) of each added line in the staged diff that holds a private key or a known token shape
    (scripts/redact.py PRIVATE_KEY, KNOWN_TOKEN); None outside Git. Narrower than the memory check, whose key=value
    shape matches ordinary code. Lines already committed are not read, and a line with allow-secret is skipped."""
    diff = git(root, 'diff', '--cached', '-U0', '--no-color', '--no-ext-diff', '--diff-filter=d')
    if diff is None:
        return None
    found: list[tuple[str, int]] = []
    path: str | None = None
    number, header = 0, False
    for line in diff.splitlines():
        if line.startswith('diff --git '):
            path, header = None, True
        elif header and line.startswith('+++ '):
            path = line[6:] if line.startswith('+++ b/') else None
        elif line.startswith('@@'):
            header = False
            match = re.match(r'@@ -\S+ \+(\d+)', line)
            number = int(match[1]) if match else 0
        elif not header and line.startswith('+'):
            text = line[1:]
            if path and ALLOW_SECRET not in text:
                text = PLACEHOLDER.sub('', text)
                if PRIVATE_KEY.search(text) or KNOWN_TOKEN.search(text):
                    found.append((path, number))
            number += 1
    return found


def prose_lines(text: str) -> Iterator[tuple[int, str]]:
    """Ignore fenced examples; they cannot supply metadata or validation."""
    fence: str | None = None
    for number, line in enumerate(text.splitlines(), 1):
        marker = re.match(r'^\s*([' + chr(96) + r']{3,}|~{3,})', line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            yield number, ''
        else:
            yield number, line if fence is None else ''


HANDOFF_NAME = re.compile(r'(\d{4}-\d{2}-\d{2})-.+\.md')
HANDOFF_ISSUE = re.compile(r'(?<![\w/&#.-])#(\d{1,7})(?!\w)')  # sessions.py MENTION
HANDOFF_LINES = 100  # config/commands/ap-handoff.md step 6: about 100 lines, about 120 with the data sections
HANDOFF_DATA_LINES = 120


def tracker_enabled(root: Path | str | None) -> bool:
    """False when config/tracker.json says kind none, or kind auto and origin is neither GitHub nor GitLab (or root is
    unknown): then no Open item needs an issue."""
    if root is None:
        return False
    try:
        data = json.loads((Path(root) / 'config/tracker.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = None  # no file: the default kind is auto
    kind = data.get('kind', 'auto') if isinstance(data, dict) else 'auto'
    if kind != 'auto':
        return kind != 'none'
    url = (git(root, 'remote', 'get-url', 'origin') or '').strip().lower()  # as sessions.py tracker_kind
    return 'github' in url or 'gitlab' in url


def open_without_issue(text: str) -> list[int]:
    """The lines of a handoff's top-level Open bullets that name no issue."""
    section = ''
    items: list[tuple[int, str]] = []  # line and text of each top-level Open bullet with its continuation lines
    for number, line in prose_lines(text):
        if line.startswith('## '):
            section = line[3:].strip()
            continue
        if section != 'Open' or not line.strip():
            continue
        bullet = re.match(r'(?:[-*]|\d+\.)\s+(.*)', line)
        if bullet and not line[:1].isspace():
            items.append((number, bullet[1]))
        elif items:
            items[-1] = (items[-1][0], items[-1][1] + ' ' + line.strip())
    return [number for number, item in items if item.strip() != 'None.' and not HANDOFF_ISSUE.search(item)]


def handoff_length(text: str) -> tuple[int, int]:
    """(lines, limit) of a handoff; clear_handoff.py --arm refuses one over its limit."""
    limit = HANDOFF_DATA_LINES if re.search(r'^## Data (?:changes|state)\b', text, re.M) else HANDOFF_LINES
    return len(text.splitlines()), limit


def handoff_warnings(path: Path, tracker: bool) -> list[tuple[int, str]]:
    """(line, message) for a handoff: an Open item without an issue number, no Resume, or over the length limit."""
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return []
    found: list[tuple[int, str]] = []
    if tracker:
        found += [(number, 'Open item without an issue: add `-> #N` (or the issue number in its text)')
                  for number in open_without_issue(text)]
    body = re.search(r'^## Resume[ \t]*\n(.*?)(?=^## |\Z)', text, re.M | re.S)
    if not body or body[1].strip() in ('', 'None.'):
        found.append((1, 'missing or empty ## Resume section'))
    lines, limit = handoff_length(text)
    if lines > limit:
        found.append((1, f'{lines} lines; keep a handoff under about {limit} (ap-handoff step 6)'))
    return found


def inspect_memory(directory: Path | str, *, today: date | None = None,
                   root: Path | str | None = None, handoff_since: date | None = None) -> tuple[list[str], list[str]]:
    """Errors and warnings; with root, also warn about Paths globs that match no file of that repository. Handoffs
    in sessions/ (not archive/) dated handoff_since (default: today) or later get the checks of handoff_warnings."""
    directory = Path(directory)
    today = today or date.today()
    errors: list[str] = []
    warnings: list[str] = []
    records: dict[str, tuple[dict[str, str], dict[str, int], dict[str, list[str]]]] = {}

    def fail(path: Path, line: int, message: str) -> None:
        errors.append(f'{path}:{line}: {message}')

    def warn(path: Path, line: int, message: str) -> None:
        warnings.append(f'{path}:{line}: {message}')

    def read(path: Path) -> Lines:
        try:
            return list(prose_lines(path.read_text(encoding='utf-8')))
        except (OSError, UnicodeError) as error:
            fail(path, 1, str(error))
            return []

    files = repository_files(root) if root is not None else None
    try:
        note_prefix = (directory.resolve().relative_to(Path(root).resolve()).as_posix() + '/'
                       if files is not None and root is not None else None)
    except ValueError:
        note_prefix = None  # notes outside the repository have no history there
    for path in sorted(directory.rglob('*.md')):
        for number in secret_lines(path):
            fail(path, number, 'looks like a credential (a shape scripts/redact.py masks); remove it, '
                               'or write a <placeholder>')

    index = directory / 'README.md'
    rows: dict[str, tuple[int, list[str]]] = {}
    in_index = False
    header = False
    for number, line in read(index):
        if line.startswith('## '):
            in_index = line == '## Index'
            continue
        if not in_index or not line.strip():
            continue
        if not line.startswith('|'):
            if header:
                break
            continue
        cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
        if cells == ['Note', 'Topic', 'Status', 'Updated']:
            header = True
            continue
        if all(re.fullmatch(r':?-+:?', cell) for cell in cells):
            continue
        if not header or len(cells) != 4:
            fail(index, number, 'expected Note | Topic | Status | Updated table row')
            continue
        link = re.fullmatch(r'\[[^\]]+\]\(([^)]+)\)', cells[0])
        name = link[1] if link else ''
        if not name or Path(name).name != name or name in RESERVED or not name.endswith('.md'):
            fail(index, number, 'Note must link to a topic.md file in this directory')
            continue
        if name in rows:
            fail(index, number, f'duplicate index entry: {name}')
        rows[name] = (number, cells)
        if not substantive(cells[1]):
            fail(index, number, 'Topic must be nonempty and not a placeholder')
    if not header:
        fail(index, 1, 'missing Index table with Note | Topic | Status | Updated columns')

    notes = sorted(path for path in directory.glob('*.md') if path.name not in RESERVED)
    for path in notes:
        lines = read(path)
        if not lines or not re.fullmatch(r'# \S.*', lines[0][1]):
            fail(path, 1, 'expected a title on the first line')
        metadata, locations, problems = note_metadata(lines)
        for number, problem in problems:
            fail(path, number, problem)
        for key in FIELDS:
            if key not in metadata or not substantive(metadata[key]):
                fail(path, 1, f'{key} is required and must not be a placeholder')
        if metadata.get('Status') not in STATUSES:
            fail(path, 1, 'Status must be candidate, approved or deprecated')
        dates: dict[str, date] = {}
        for key in ('Created', 'Updated'):
            try:
                dates[key] = parse_date(metadata.get(key, ''))
            except ValueError:
                fail(path, 1, f'{key} must be a real date in YYYY-MM-DD format')
        if len(dates) == 2 and dates['Created'] > dates['Updated']:
            fail(path, 1, 'Created must not be later than Updated')

        if 'Review after' in metadata:
            number = locations['Review after']
            try:
                review = parse_date(metadata['Review after'])
                if 'Created' in dates and review < dates['Created']:
                    fail(path, number, 'Review after must not be earlier than Created')
                elif review < today and metadata.get('Status') in {'candidate', 'approved'}:
                    warn(path, number, f'review overdue since {review.isoformat()} (status unchanged)')
            except ValueError:
                fail(path, number, 'Review after must be a real date in YYYY-MM-DD format')
        if 'Paths' in metadata:
            number = locations['Paths']
            try:
                globs = parse_paths(metadata['Paths'])
            except ValueError as error:
                fail(path, number, f'Paths needs repository-relative globs separated by commas, without braces, '
                                   f'brackets or . and .. segments: {str(error)!r}')
            else:
                if files is not None and metadata.get('Status') in {'candidate', 'approved'}:
                    for glob in globs:
                        if not any(glob_regex(glob).fullmatch(rel) for rel in files):
                            warn(path, number, f'Paths glob matches no file: {glob}')
                    if 'Updated' in dates and note_prefix is not None and root is not None:
                        signal = path_changes(root, note_prefix + path.name, metadata['Updated'], globs)
                        if signal:
                            warn(path, number, signal)
        links: dict[str, list[str]] = {}
        for field in LINK_FIELDS:
            if field not in metadata:
                links[field] = []
                continue
            value = metadata[field]
            number = locations[field]
            link_pattern = r'\[[^\]]+\]\(([^)]+)\)'
            if not re.fullmatch(link_pattern + r'(?:,\s*' + link_pattern + r')*', value):
                fail(path, number, f'{field} requires [Title](topic.md) links separated by commas')
                links[field] = []
                continue
            targets = re.findall(link_pattern, value)
            if field == 'Replaced by' and len(targets) != 1:
                fail(path, number, 'Replaced by accepts exactly one successor')
            links[field] = []
            for target in targets:
                if Path(target).name != target or target in RESERVED or not target.endswith('.md'):
                    fail(path, number, f'{field} must link to a topic.md file in this directory')
                elif target == path.name:
                    fail(path, number, f'{field} cannot reference the same note')
                elif target in links[field]:
                    fail(path, number, f'duplicate {field} link: {target}')
                else:
                    links[field].append(target)
        records[path.name] = (metadata, locations, links)

        in_validation = False
        validation_dates: list[date] = []
        for number, line in lines:
            if line.startswith('## '):
                in_validation = line == '## Validation'
            elif in_validation and line.strip():
                match = re.fullmatch(r'- (\d{4}-\d{2}-\d{2}):\s*(.+)', line)
                if not match or not substantive(match[2]):
                    fail(path, number, 'Validation requires - YYYY-MM-DD: evidence or reason')
                    continue
                try:
                    validation_dates.append(parse_date(match[1]))
                except ValueError:
                    fail(path, number, 'invalid Validation date')
        if not validation_dates:
            fail(path, 1, 'Validation needs at least one dated evidence or reason entry')
        for validated in validation_dates:
            if ('Created' in dates and validated < dates['Created']) or ('Updated' in dates and validated > dates['Updated']):
                fail(path, 1, 'Validation date must be between Created and Updated')
        if metadata.get('Status') == 'approved' and validation_dates and 'Updated' in dates \
                and max(validation_dates) < dates['Updated']:
            warn(path, 1, f'approved note changed after its last validation (newest Validation '
                          f'{max(validation_dates).isoformat()} is before Updated {dates["Updated"].isoformat()}); '
                          f'validate it again or return it to candidate')
        if path.name not in rows:
            fail(path, 1, 'note missing from index; add its row to the Index table in README.md')
        else:
            number, cells = rows[path.name]
            for key, cell in [('Status', cells[2]), ('Updated', cells[3])]:
                if cell != metadata.get(key):
                    fail(index, number, f'{path.name}: {key} does not match note; copy it from the note into this row')
    names = {path.name for path in notes}
    for name, (number, _) in rows.items():
        if name not in names:
            fail(index, number, f'indexed note does not exist: {name}; remove the row or restore the note')
    conflict_pairs: set[tuple[str, ...]] = set()
    for name, (metadata, locations, links) in records.items():
        path = directory / name
        for field, targets in links.items():
            for target in targets:
                number = locations[field]
                if target not in records:
                    fail(path, number, f'{field} target does not exist: {target}')
                    continue
                other, _, other_links = records[target]
                if field in ('Replaced by', 'Replaces'):
                    reciprocal = 'Replaces' if field == 'Replaced by' else 'Replaced by'
                    if name not in other_links[reciprocal]:
                        fail(path, number, f'{target} must link back with {reciprocal}')
                    if field == 'Replaced by' and metadata.get('Status') != 'deprecated':
                        warn(path, number, f'note has a successor but is not deprecated: {target}')
                elif metadata.get('Status') in {'candidate', 'approved'} and other.get('Status') in {'candidate', 'approved'}:
                    pair = tuple(sorted((name, target)))
                    if pair not in conflict_pairs:
                        conflict_pairs.add(pair)
                        warn(path, number, f'unresolved declared conflict: {pair[0]} <-> {pair[1]} (statuses unchanged)')

    # Each note has at most one successor; walk the chains without recursion.
    reported_cycles: set[frozenset[str]] = set()
    for start in sorted(records):
        chain: list[str] = []
        current = start
        while current in records:
            if current in chain:
                cycle = chain[chain.index(current):]
                cycle_key = frozenset(cycle)
                if cycle_key not in reported_cycles:
                    reported_cycles.add(cycle_key)
                    fail(directory / current, 1, 'replacement cycle: ' + ' -> '.join(cycle + [current]))
                break
            chain.append(current)
            successors = records[current][2]['Replaced by']
            if not successors:
                break
            current = successors[0]
    tracker = tracker_enabled(root)
    for path in sorted((directory / 'sessions').glob('*.md')):
        named = HANDOFF_NAME.fullmatch(path.name)
        if not named:
            continue
        try:
            dated = parse_date(named[1])
        except ValueError:
            continue
        if dated >= (handoff_since or today):
            for number, message in handoff_warnings(path, tracker):
                warn(path, number, message)
    return errors, warnings


def candidates(directory: Path | str) -> list[str]:
    """Names of the notes whose Status is candidate: unverified until a checked source or a user decision approves them."""
    found: list[str] = []
    for path in sorted(Path(directory).glob('*.md')):
        if path.name in RESERVED:
            continue
        for _, line in prose_lines(path.read_text(encoding='utf-8')):
            if line.startswith('## '):
                break
            if line.strip() == 'Status: candidate':
                found.append(path.name)
                break
    return found


def check_memory(directory: Path | str) -> list[str]:
    """Compatibility helper: schema errors only; CLI also reports warnings."""
    return inspect_memory(directory)[0]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=ROOT / 'docs/agent-memory')
    parser.add_argument('--root', type=Path, default=ROOT, help='repository whose files Paths globs must match (default: this one)')
    parser.add_argument('--today', type=parse_date, help='calendar date for review warnings (YYYY-MM-DD; default: local date)')
    parser.add_argument('--handoff-since', type=parse_date, metavar='YYYY-MM-DD',
                        help='warn about handoffs in sessions/ dated this day or later (default: --today, so only a '
                             'new handoff warns and old ones stay quiet)')
    parser.add_argument('--warnings-as-errors', action='store_true', help='also fail on overdue reviews, declared conflicts or handoff warnings')
    parser.add_argument('--staged', action='store_true', help='also refuse added lines of the staged diff (in --root) that '
                        'hold a private key or a known token shape (commit hook)')
    args = parser.parse_args(argv)
    errors, warnings = inspect_memory(args.directory, today=args.today, root=args.root, handoff_since=args.handoff_since)
    if args.staged:
        found = staged_secrets(args.root)
        if found is None:
            errors.append(f'{args.root}: --staged needs a Git repository')
        for path, number in found or []:
            errors.append(f'{path}:{number}: staged line looks like a credential (a private key or a known token shape); '
                          f'remove it, write a <placeholder>, or add {ALLOW_SECRET} to a deliberate fake such as a test fixture')
    for error in errors:
        print(error, file=sys.stderr)
    for warning in warnings:
        print('warning: ' + warning, file=sys.stderr)
    failed = bool(errors) or (args.warnings_as_errors and bool(warnings))
    if not failed:
        print('Memory check passed' + (f' ({len(warnings)} warning(s))' if warnings else ''))
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
