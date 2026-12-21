#!/usr/bin/env python3
"""Claude Code hooks that keep secrets in Bash output away from the model, best effort.

PostToolUse (matcher Bash): masks credential shapes (redact.redact()) and the exact secret values of the project's
.env* files in the command's stdout and stderr, and returns the result as updatedToolOutput in the Bash tool's own
shape (the tool_response object with only stdout and stderr changed), with a short note in additionalContext. Nothing
to mask, or an image result: no output, so Claude reads the original. The command has already run with the real
values, and Claude Code's telemetry and transcript tooling may keep the original output; a secret of another shape
stays.

PreToolUse (matcher Edit|Write): asks before an edit would add the placeholder (more [REDACTED] marks in the new text
than in the text it replaces, or in the file a Write replaces), since the model only saw the placeholder and would
write it where the value belongs.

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
PLACEHOLDER = '[REDACTED'   # redact() writes [REDACTED] and [REDACTED PRIVATE KEY]
MARK = '[REDACTED]'
# .env files that hold examples, not the project's values.
TEMPLATES = ('.example', '.sample', '.template', '.dist', '.defaults')
ASSIGNMENT = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(.*?)\s*$')
# shortcut: Read, Grep and other tools are not covered, since the hooks reference documents only the Bash output shape
# for updatedToolOutput (checked 2026-12-22); add them once their shapes are documented.


def env_values(root: Path) -> list[str]:
    """The secret values of root's .env* files, longest first: a value of a secret-looking name (KEY in redact.py) of 6
    characters or more, and any value of 16 or more that mixes letters and digits without spaces (a token)."""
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
            if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
                value = value[1:-1]
            elif ' #' in value:   # an unquoted value's trailing comment
                value = value.split(' #', 1)[0].rstrip()
            secret_name = re.fullmatch(KEY, name, re.I) is not None
            token = (len(value) >= 16 and not re.search(r'\s', value) and re.search(r'[A-Za-z]', value) is not None
                     and re.search(r'\d', value) is not None)
            if (secret_name and len(value) >= 6) or token:
                found.add(value)
    return sorted(found, key=len, reverse=True)


def masked(text: str, values: list[str]) -> str:
    """text with credential shapes and the exact values masked."""
    for value in values:
        text = text.replace(value, MARK)
    return redact(text)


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
    count = sum(str(updated.get(key, '')).count(PLACEHOLDER) - str(response.get(key, '')).count(PLACEHOLDER)
                for key in ('stdout', 'stderr'))
    note = (f'agent-pack output_redact.py masked {count} secret-like value(s) in this Bash output as [REDACTED] '
            '(best effort; the command ran with the real values). Do not write the placeholder into files; ask the '
            'user for a value you need.')
    return {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'updatedToolOutput': updated,
                                   'additionalContext': note}}


def before_edit(event: dict[str, Any]) -> dict[str, Any]:
    """The PreToolUse result for Edit or Write: ask when the new text adds the placeholder, else {}."""
    given = event.get('tool_input')
    if event.get('tool_name') not in ('Edit', 'Write') or not isinstance(given, dict):
        return {}
    path = str(given.get('file_path') or '')
    if event['tool_name'] == 'Edit':
        new, old = given.get('new_string'), given.get('old_string')
    else:
        new, old = given.get('content'), ''
        try:
            old = Path(path).read_text(encoding='utf-8', errors='replace') if path and Path(path).is_file() else ''
        except OSError:
            old = ''
    if not isinstance(new, str) or new.count(PLACEHOLDER) <= (old.count(PLACEHOLDER) if isinstance(old, str) else 0):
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
