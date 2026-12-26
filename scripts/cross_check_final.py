"""The form check of a run's final-result.md (`cross_check.py final-check`): every task of its `## Tasks` section has
an `Evidence:` item that cites a path:line, an `Acceptance criteria:` item and a `Found by:` item, and every path:line
a task cites exists at the run's checked commit. It reads the form only: whether a task is right, and whether a cited
line says what the task claims, stays the check of the session that wrote the file."""
import re
import subprocess
from collections.abc import Iterable, Iterator
from pathlib import Path

from cross_check_common import RunError
from cross_check_status import read_status

# The labelled items the check reads, as templates/cross-check/final.md names them (in English in every `language`):
# the word a label starts with, the label as the messages print it, and what the item is for.
PARTS = (('Evidence', 'Evidence:', ''), ('Acceptance', 'Acceptance criteria:', ''),
         ('Found by', 'Found by:', ' (who found it and how this session confirmed it)'))
# `- Evidence: text`, `- **Acceptance criteria:** text`, `- Acceptance (fix): text`, `- Found by both agents; ...`, or
# the label alone with its text on the lines below.
LABEL = re.compile(r'\s*(?:[-*]\s+)?\**(' + '|'.join(part[0] for part in PARTS) + r')\b(.*)', re.I)
BULLET = re.compile(r'\s*[-*]\s')
# A line that starts with the name of a part of a task, as the template lists them, and a colon: wherever it stands,
# it is no text of the item above it.
PART = re.compile(r'\s*(?:[-*]\s+)?\**(?:Checked scenarios|Evidence|Defect|Unresolved rule|Consequences|Proposed change'
                  r'|Acceptance|Found by)\b[^:\n]{0,40}:', re.I)
# path:line or path:line-line, the path from the repository root. An extension starts with a letter (127.0.0.1:8080
# is no citation), and a path under / or ~ is not the repository's. A backtick span that is one citation and nothing
# else is one path, so `src/my file.py:1` is not file.py:1; any other span is read like the text around it.
LINES = r':(\d+)(?:-(\d+))?'
CITATION = re.compile(r'`((?:[\w.-][\w. -]*/)*[\w.-][\w. -]*\.[A-Za-z]\w*)' + LINES + '`'
                      r'|(?<![\w./~-])((?:[\w.-]+/)*[\w.-]+\.[A-Za-z]\w*)' + LINES)


def fenced(lines: Iterable[str]) -> Iterator[tuple[str, bool]]:
    """Each line with whether it belongs to a code fence, the two lines that open and close it included. A fence
    closes with its own character (` or ~), at least as many as opened it, so a longer fence holds a shorter one as
    text; one that is not closed runs to the end."""
    fence = ''
    for line in lines:
        mark = re.match(r'\s*(?:[-*]\s+)?(`{3,}|~{3,})(.*)', line)
        opened = fence
        if fence and mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not mark[2].strip():
            fence = ''
        elif not fence and mark and not (mark[1][0] == '`' and '`' in mark[2]):
            fence = mark[1]
        yield line, bool(opened or fence)


def tasks_of(text: str) -> list[tuple[str, list[str]]] | None:
    """The tasks of the `## Tasks` section as (name, lines), the name being the heading up to its title and the lines
    starting with the heading; None without that section. A heading inside a code fence is text."""
    tasks: list[tuple[str, list[str]]] | None = None
    for line, inside in fenced(text.splitlines()):
        heading = None if inside else re.match(r'(#{1,3})\s+(.*)', line)
        if heading and len(heading[1]) < 3:
            if tasks is not None:
                break
            if len(heading[1]) == 2 and re.match(r'(?:\d+\.\s*)?Tasks\b', heading[2], re.I):
                tasks = []
        elif heading and tasks is not None:
            tasks.append((re.split(r':\s| - ', heading[2])[0].strip()[:60], [line]))
        elif tasks:
            tasks[-1][1].append(line)
    return tasks


def items_of(lines: list[str]) -> dict[str, str]:
    """The text of each labelled item of a task, by the word its label starts with: the rest of the label's line (the
    label's own words up to its colon left out) and the lines below it up to a blank line or the next item. The items
    are the least indented bullets and labels of the task: a deeper line is no item, and it is text of the item above
    it unless it names a part of a task (a sibling indented by mistake fills no empty item). Every line of a code
    fence is text."""
    def depth(line: str) -> int:
        return len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())

    rows = list(fenced(lines))
    level = min((depth(line) for line, inside in rows if not inside and (BULLET.match(line) or LABEL.match(line))), default=0)
    found: dict[str, str] = {}
    current = None
    for line, inside in rows:
        text = inside or bool(line.strip()) and not PART.match(line) and (depth(line) > level or not BULLET.match(line))
        if match := None if inside or depth(line) > level else LABEL.match(line):
            current = next(part[0] for part in PARTS if part[0].lower() == match[1].lower())
            found.setdefault(current, re.sub(r'^[^:\n]{0,40}:', '', match[2], count=1))
        elif not text:
            current = None
        elif current:
            found[current] += '\n' + line
    return {label: re.sub(r'^[\s*]+|[\s*]+$', '', text) for label, text in found.items()}


def citations(text: str) -> list[tuple[str, str, int, int]]:
    """The places the text cites, each once, in the order met: as written, the path, the line and the last line of a
    range (the line again without one). A number of more than nine digits is printed by its first nine and counts as
    a line no file has: int() refuses more than 4300 digits, and the first digits alone would be another line."""
    def line(digits: str) -> int:
        digits = digits.lstrip('0')
        return int(digits or 0) if len(digits) < 10 else 10 ** 9

    found: dict[tuple[str, str, int, int], None] = {}
    for match in CITATION.finditer(text):
        path, first, last = match.group(1, 2, 3) if match[1] else match.group(4, 5, 6)
        written, lines = match[0].strip('`').rsplit(':', 1)
        place = written + ':' + re.sub(r'(\d{9})\d+', r'\1...', lines)
        found[place, path.removeprefix('./'), line(first), line(last or first)] = None
    return list(found)


def lines_at(repo: Path, sha: str, path: str) -> int | None:
    """How many lines the file has at the commit; None when the commit has no such file."""
    shown = subprocess.run(['git', '-C', str(repo), 'cat-file', 'blob', f'{sha}:{path}'], capture_output=True)
    if shown.returncode:
        return None
    return shown.stdout.count(b'\n') + bool(shown.stdout and not shown.stdout.endswith(b'\n'))


def final_problems(folder: Path) -> tuple[list[str], str]:
    """The problems in the form of the run's final-result.md, one line each, and the line that sums the check up."""
    def count(number: int, noun: str) -> str:
        return f'{number} {noun}' + ('' if number == 1 else 's')

    def done(problems: list[str], ok: str) -> tuple[list[str], str]:
        if problems:
            return problems, f"final-result: {count(len(problems), 'problem')}; correct final-result.md and run final-check again"
        return problems, f'final-result: form ok ({ok})'

    try:
        status = read_status(folder)
    except (OSError, ValueError) as error:
        raise RunError(f'{folder.name}: status.json cannot be read ({error})') from None
    if not (isinstance(status, dict) and all(status.get(key) and isinstance(status[key], str) for key in ('repo', 'sha'))):
        raise RunError(f'{folder.name}: status.json names no repo and sha, so there is no checked commit to read')
    try:
        tasks = tasks_of((folder / 'final-result.md').read_text(encoding='utf-8'))
    except OSError:
        return done(['no final-result.md in the run folder'], '')
    except ValueError:
        return done(['final-result.md is not UTF-8 text'], '')
    if tasks is None:
        return done(['no `## Tasks` section'], '')
    repo, sha, read = Path(status['repo']), status['sha'], not status.get('with_changes')
    problems: list[str] = []
    sizes: dict[str, int | None] = {}
    places = 0
    for name, lines in tasks:
        items = items_of(lines)
        for word, label, purpose in PARTS:
            if not items.get(word):
                problems.append(f'{name}: no `{label}` item{purpose}')
            elif word == 'Evidence' and not CITATION.search(items[word]):
                problems.append(f'{name}: its `{label}` item cites no path:line')
        for place, path, first, last in citations('\n'.join(lines)) if read else ():
            if path not in sizes:
                sizes[path] = lines_at(repo, sha, path)
            size = sizes[path]
            places += 1
            if size is None:
                problems.append(f'{name}: {place} names no file at {sha[:12]}; write the path from the repository root')
            elif not 1 <= first <= last <= size:
                problems.append(f"{name}: {place} is past the end of the file at {sha[:12]} ({count(size, 'line')})")
    if not read:
        return done(problems, f"{count(len(tasks), 'task')}; cited places not read: the run applied uncommitted changes, "
                              'so its lines are not those of the commit')
    return done(problems, f"{count(len(tasks), 'task')}, {count(places, 'cited place')} read at {sha[:12]}")
