"""The form check of a run's final-result.md (`cross_check.py final-check`): every task of its `## Tasks` section has
an `Evidence:` item that cites a path:line, an `Acceptance criteria:` item and a `Found by:` item, and every path:line
a task cites exists at the run's checked commit. It reads the form only: whether a task is right, and whether a cited
line says what the task claims, stays the check of the session that wrote the file."""
import re
import subprocess
from pathlib import Path

from cross_check_status import read_status

# The labelled items the check reads, as templates/cross-check/final.md names them (in English in every `language`):
# the word a label starts with, the label as the messages print it, and what the item is for.
PARTS = (('Evidence', 'Evidence:', ''), ('Acceptance', 'Acceptance criteria:', ''),
         ('Found by', 'Found by:', ' (who found it and how this session confirmed it)'))
# `- Evidence: text`, `- **Acceptance criteria:** text`, `- Acceptance (fix): text`, `- Found by both agents; ...`, or
# the label alone with its text on the lines below.
LABEL = re.compile(r'\s*(?:[-*]\s+)?\**(' + '|'.join(part[0] for part in PARTS) + r')\b(.*)', re.I)
# path:line or path:line-line, the path from the repository root. An extension starts with a letter (127.0.0.1:8080
# is no citation), and a path under / or ~ is not the repository's.
CITATION = re.compile(r'(?<![\w./~-])((?:[\w.-]+/)*[\w.-]+\.[A-Za-z]\w*):(\d+)(?:-(\d+))?')


def tasks_of(text: str) -> list[tuple[str, list[str]]] | None:
    """The tasks of the `## Tasks` section as (name, lines), the name being the heading up to its title; None without
    that section. A heading inside a code fence is text."""
    tasks: list[tuple[str, list[str]]] | None = None
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith('```'):
            fenced = not fenced
        heading = None if fenced else re.match(r'(#{1,3})\s+(.*)', line)
        if heading and len(heading[1]) < 3:
            if tasks is not None:
                break
            if len(heading[1]) == 2 and re.match(r'(?:\d+\.\s*)?Tasks\b', heading[2], re.I):
                tasks = []
        elif heading and tasks is not None:
            tasks.append((re.split(r':\s| - ', heading[2])[0].strip()[:60], []))
        elif tasks:
            tasks[-1][1].append(line)
    return tasks


def items_of(lines: list[str]) -> dict[str, str]:
    """The text of each labelled item of a task, by the word its label starts with: the rest of the label's line (the
    label's own words up to its colon left out) and the lines below it up to a blank line or the next item."""
    found: dict[str, str] = {}
    current = None
    for line in lines:
        if match := LABEL.match(line):
            current = next(part[0] for part in PARTS if part[0].lower() == match[1].lower())
            found.setdefault(current, re.sub(r'^[^:\n]{0,40}:', '', match[2], count=1))
        elif current and line.strip() and not re.match(r'[-*]\s', line):
            found[current] += '\n' + line
        else:
            current = None
    return {label: text.strip(' *\n') for label, text in found.items()}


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

    status = read_status(folder)
    try:
        tasks = tasks_of((folder / 'final-result.md').read_text())
    except OSError:
        return done(['no final-result.md in the run folder'], '')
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
        for cited in dict.fromkeys(match.group(0, 1, 2, 3) for match in CITATION.finditer('\n'.join(lines))) if read else ():
            place, path, first, last = cited
            path = path.removeprefix('./')
            if path not in sizes:
                sizes[path] = lines_at(repo, sha, path)
            size = sizes[path]
            places += 1
            if size is None:
                problems.append(f'{name}: {place} names no file at {sha[:12]}; write the path from the repository root')
            elif not 1 <= int(first) <= int(last or first) <= size:
                problems.append(f"{name}: {place} is past the end of the file at {sha[:12]} ({count(size, 'line')})")
    if not read:
        return done(problems, f"{count(len(tasks), 'task')}; cited places not read: the run applied uncommitted changes, "
                              'so its lines are not those of the commit')
    return done(problems, f"{count(len(tasks), 'task')}, {count(places, 'cited place')} read at {sha[:12]}")
