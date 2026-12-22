#!/usr/bin/env python3
"""Claude Code hooks that keep secrets in Bash output away from the model, best effort.

PostToolUse (matcher Bash): masks credential shapes (redact.redact()) and the exact secret values of the project's
.env* files in the command's stdout and stderr, and returns the result as updatedToolOutput in the Bash tool's own
shape (the tool_response object with only stdout and stderr changed), with a short note in additionalContext. Nothing
to mask, or an image result: no output, so Claude reads the original. The command has already run with the real
values, and Claude Code's telemetry and transcript tooling may keep the original output; a secret of another shape
stays.

PreToolUse (matcher Edit|Write|MultiEdit|NotebookEdit): asks before an edit would add the placeholder (more [REDACTED]
and [REDACTED PRIVATE KEY] marks in the new text than in the text it replaces, or in the file a Write replaces), since
the model only saw the placeholder and would write it where the value belongs.

AGENT_PACK_REDACT_OUTPUT=0 in Claude Code's environment turns both off. On any error of its own the hook prints {} and
exits 0: the output then reaches Claude unmasked.

Usage:
  python3 scripts/output_redact.py --hook     # stdin: Claude Code's PostToolUse or PreToolUse input
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
from redact import KEY, redact  # noqa: E402 (after dont_write_bytecode)

ROOT = Path(__file__).resolve().parents[1]
MARK = '[REDACTED]'
PLACEHOLDERS = (MARK, '[REDACTED PRIVATE KEY]')   # what redact() writes
# .env files that hold examples, not the project's values.
TEMPLATES = ('.example', '.sample', '.template', '.dist', '.defaults')
ASSIGNMENT = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(.*?)\s*$')
# shortcut: Read, Grep and other tools are not covered, since the hooks reference documents only the Bash output shape
# for updatedToolOutput (checked 2026-12-22); add them once their shapes are documented.


def token(value: str) -> bool:
    """Whether value looks like a token: 16 characters or more that mix letters and digits without spaces, /, :, . or a
    leading - (not a URL, path, host name or flag)."""
    return (len(value) >= 16 and not re.search(r'[\s/:.]', value) and not value.startswith('-')
            and re.search(r'[A-Za-z]', value) is not None and re.search(r'\d', value) is not None)


def env_values(root: Path) -> list[str]:
    """The secret values of root's .env* files, longest first: a value of a secret-looking name (KEY in redact.py) of 6
    characters or more, and any value of 16 or more that mixes letters and digits without spaces, /, :, . or a leading
    - (a token, not a URL, path, host name or flag). The decoded form of a double-quoted value with escapes is added
    when it meets the same rule."""
    found: set[str] = set()
    for path in sorted(root.glob('.env*')):
        if not path.is_file() or path.name.endswith(TEMPLATES):
            continue
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        for line in text.splitlines():
            match = ASSIGNMENT.match(line)
            if not match or line.lstrip().startswith('#'):
                continue
            name, value = match.groups()
            candidates = []
            if value[:1] in ('"', "'"):   # a quoted value ends at its closing quote (not an escaped \" inside "...")
                quoted = re.match(r'"((?:[^"\\]|\\.)*)"' if value[0] == '"' else r"'([^']*)'", value)
                value = quoted.group(1) if quoted else value[1:]
                decoded = re.sub(r'\\(["\\])', r'\1', value) if quoted and quoted.group(0)[0] == '"' else value
                if decoded != value:
                    candidates.append(decoded)   # the value the shell reads
            elif ' #' in value:   # an unquoted value's trailing comment
                value = value.split(' #', 1)[0].rstrip()
            secret_name = re.fullmatch(KEY, name, re.I) is not None
            found.update(item for item in (value, *candidates) if (secret_name and len(item) >= 6) or token(item))
    return sorted(found, key=len, reverse=True)


def placeholders(text: str) -> int:
    """How many redaction placeholders text holds."""
    return sum(text.count(mark) for mark in PLACEHOLDERS)


def masked(text: str, values: list[str]) -> str:
    """text with credential shapes masked first (a short value inside a token must not break its shape), then the exact
    values in one pass, longest first, that leaves the placeholders redact() wrote as they are."""
    text = redact(text)
    if not values:
        return text
    marks = sorted(PLACEHOLDERS, key=len, reverse=True)
    pattern = re.compile('|'.join(re.escape(value) for value in (*marks, *values)))
    return pattern.sub(lambda match: match.group(0) if match.group(0) in PLACEHOLDERS else MARK, text)


# Observed live (Claude Code 2.1.352, 2026-12-22): the Bash tool_response holds stdout, stderr, interrupted, isImage
# and noOutputExpected; the updatedToolOutput is what the model reads, the transcript keeps the original; in auto mode
# before_edit's ask goes to the auto mode classifier, not to the user.
def after_bash(event: dict[str, Any], root: Path) -> dict[str, Any]:
    """The PostToolUse result for a Bash call: updatedToolOutput when something was masked, else {}."""
    response = event.get('tool_response')
    if event.get('tool_name') != 'Bash' or not isinstance(response, dict) or response.get('isImage'):
        return {}
    values = env_values(root)
    updated = dict(response)
    for key in ('stdout', 'stderr'):
        if isinstance(response.get(key), str):
            updated[key] = masked(response[key], values)
    if updated == response:
        return {}
    count = max(1, sum(placeholders(str(updated.get(key, ''))) - placeholders(str(response.get(key, '')))
                       for key in ('stdout', 'stderr')))
    note = (f'agent-pack output_redact.py masked {count} secret-like value(s) in this Bash output as [REDACTED] '
            '(best effort; the command ran with the real values). Do not write the placeholder into files; ask the '
            'user for a value you need.')
    return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'updatedToolOutput': updated,
                                   'additionalContext': note}}


def added_placeholders(new: Any, old: Any) -> int | None:
    """How many placeholders new adds over old; None when new is not text."""
    if not isinstance(new, str):
        return None
    return placeholders(new) - (placeholders(old) if isinstance(old, str) else 0)


def before_edit(event: dict[str, Any]) -> dict[str, Any]:
    """The PreToolUse result for Edit, Write, MultiEdit or NotebookEdit: ask when the new text adds the placeholder,
    else {}. A NotebookEdit counts the cell it replaces as empty."""
    given = event.get('tool_input')
    if event.get('tool_name') not in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit') or not isinstance(given, dict):
        return {}
    path = str(given.get('file_path') or given.get('notebook_path') or '')
    added: int | None
    if event['tool_name'] == 'Edit':
        added = added_placeholders(given.get('new_string'), given.get('old_string'))
    elif event['tool_name'] == 'MultiEdit':   # counted per edit, never on joined strings
        edits = given.get('edits')
        edits = [edit for edit in edits if isinstance(edit, dict)] if isinstance(edits, list) else []
        added = (sum(placeholders(edit['new_string']) for edit in edits if isinstance(edit.get('new_string'), str))
                 - sum(placeholders(edit['old_string']) for edit in edits if isinstance(edit.get('old_string'), str)))
    elif event['tool_name'] == 'NotebookEdit':
        added = added_placeholders(given.get('new_source'), '')
    else:
        try:
            old = Path(path).read_text(encoding='utf-8', errors='replace') if path and Path(path).is_file() else ''
        except OSError:
            old = ''
        added = added_placeholders(given.get('content'), old)
    if added is None or added <= 0:
        return {}
    reason = (f'The new text for {path or "this file"} adds the redaction placeholder [REDACTED]: output_redact.py '
              'masked a secret in earlier tool output, so this would write the placeholder where the real value '
              'belongs. Allow only if the placeholder itself is meant (AGENT_PACK_REDACT_OUTPUT=0 turns the hook off).')
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'ask',
                                   'permissionDecisionReason': reason}}


def hook(event: Any, root: Path | None = None) -> dict[str, Any]:
    if os.environ.get('AGENT_PACK_REDACT_OUTPUT') == '0' or not isinstance(event, dict):
        return {}
    if event.get('hook_event_name') == 'PostToolUse':
        return after_bash(event, root or ROOT)
    if event.get('hook_event_name') == 'PreToolUse':
        return before_edit(event)
    return {}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ['--hook']:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    result: dict[str, Any] = {}
    try:
        raw = sys.stdin.read()
        result = hook(json.loads(raw)) if raw.strip() else {}
    except Exception as error:  # a hook must never break the tool call
        print(f'output_redact: {type(error).__name__}: {error}; the output is not masked', file=sys.stderr)
        result = {}
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
