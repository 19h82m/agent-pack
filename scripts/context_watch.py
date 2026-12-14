#!/usr/bin/env python3
"""Claude Code, Codex, OpenCode and Antigravity hook: ask the agent to write or update its handoff when the context fills up.

The pack's .claude/settings.json calls it on PostToolUse (every tool) and UserPromptSubmit. It reads
the usage of the last main-conversation reply in the session's transcript (input, cache read, cache
creation and output tokens: what the context holds now; synthetic replies with no usage are skipped) and compares it with the context window. When
the context first reaches a level of AGENT_PACK_HANDOFF_AT (percent, default "40,50"), the agent
gets added context. At the lowest level: if the task is finished, update the handoff and suggest /clear or a
new session from its Resume text; mid-task, go on. At a higher level: run /ap-handoff now, updating the
handoff this session already wrote today, and start no new work: finish only the step in progress, wait for
what already runs, update the handoff and move to the next session (user decision 2026-12-11).
With AGENT_PACK_NEW_SESSION set (a command, see scripts/new_session.py) and invocation.new_session of
config/agent-pack.json (in the hook's cwd) at auto, both texts tell the agent to start the next session
itself with scripts/new_session.py once the task (after the second level: the step in progress) is
finished and nothing is in flight; at propose, to
ask the person first and run it with --confirmed after their yes; at manual (the default), neither.
Each level is named once per session; when the context drops below the lowest level again (after
a compaction), the levels start over. State: a 0600 file in the temp directory.

The window is AGENT_PACK_CONTEXT_WINDOW tokens (default 200000), for example 400000 in the env of
~/.claude/settings.json; the transcript does not record it. AGENT_PACK_CONTEXT_WATCH=0 turns the
hook off, subagents included. The main-session levels are Claude Code only; for Codex, OpenCode and
Antigravity /ap-handoff tells the agent to write a handoff at about 40 %.
A hook event inside a Claude Code subagent (agent_id in the input) is checked on its own: its tokens come from
<transcript_path without .jsonl>/subagents/agent-<agent_id>.jsonl, and once the count reaches
AGENT_PACK_SUBAGENT_HANDOFF_AT tokens (default 200000; invalid or <= 0 gives the default) the subagent is told to
finish the step in progress without committing, and end with STATUS: PARTIAL and a handoff so the parent can
start a fresh subagent on the uncommitted edits. Named once per subagent (a marker keyed by session and agent,
created with O_EXCL so overlapping hooks warn once), apart from the main session's levels.
Codex (--client codex, from the generated .codex/hooks.json on PostToolUse) watches only its subagents: a
Codex subagent's hook input carries agent_id and a transcript_path to its own rollout, whose last usage record
gives the context: token_usage_record (usage.total_tokens, written before the tool output) or event_msg token_count
(last_token_usage.total_tokens, written after the tool output; live tests with Codex 0.177.3, 2026-12-13/14). The same
threshold, text and marker apply. The main Codex session keeps the /ap-handoff rule.
OpenCode (--client opencode, from the pack's .opencode/plugins/agent-pack-context/index.ts before every model request
of a child session) passes {session_id: the parent session, agent_id: the child session, tokens: the context of its
last model call}. A context-hook push lasts only that request, so the text comes back on every call at or past the
threshold, without a marker (live test with OpenCode 2.5.1, 2026-12-14).
Antigravity (--client antigravity, from the generated .agents/hooks.json on PreInvocation, before every model call)
watches only its subagents: a subagent's conversationId differs from its rootConversationId, and its transcriptPath
is its own transcript_full.jsonl, whose last record with input_tokens gives the context (input_tokens,
cache_read_tokens and output_tokens of that model call). The text is injected as a systemMessage step, which stays in
the conversation, so it comes once per subagent with the same marker (live test with agy 1.5.30, 2026-12-14).
The hook never blocks: on any problem it prints {} and exits 0.

Usage:
  python3 scripts/context_watch.py --hook [--client codex|opencode|antigravity]   # stdin: the hook's JSON input
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

DEFAULT_WINDOW = 200_000
DEFAULT_LEVELS = (40, 50)
DEFAULT_SUBAGENT_AT = 200_000
TAIL_BYTES = 4 * 1024 * 1024


def window():
    try:
        value = int(os.environ.get("AGENT_PACK_CONTEXT_WINDOW", DEFAULT_WINDOW))
    except ValueError:
        return DEFAULT_WINDOW
    return value if value > 0 else DEFAULT_WINDOW


def subagent_threshold():
    try:
        value = int(os.environ.get("AGENT_PACK_SUBAGENT_HANDOFF_AT", DEFAULT_SUBAGENT_AT))
    except ValueError:
        return DEFAULT_SUBAGENT_AT
    return value if value > 0 else DEFAULT_SUBAGENT_AT


def levels():
    raw = os.environ.get("AGENT_PACK_HANDOFF_AT")
    if raw is None:
        return DEFAULT_LEVELS
    try:
        found = sorted({int(part) for part in raw.split(",") if part.strip()})
    except ValueError:
        return DEFAULT_LEVELS
    return tuple(level for level in found if 0 < level < 100) or DEFAULT_LEVELS


def used_tokens(transcript, sidechain=False):
    """Tokens in the context after the last main-conversation reply, or None when unknown.
    A subagent's own transcript (sidechain=True) holds only sidechain entries, which count there."""
    path = Path(transcript)
    with path.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - TAIL_BYTES))
        lines = stream.read().splitlines()
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):  # also a deeply nested line
            continue  # the first line of the tail may be cut
        if not isinstance(entry, dict) or entry.get("type") != "assistant" or (
                entry.get("isSidechain") and not sidechain):
            continue
        usage = (entry.get("message") or {}).get("usage")
        if not isinstance(usage, dict):
            continue
        keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
        total = sum(int(usage.get(key) or 0) for key in keys)
        if total:  # Claude Code's synthetic replies (limits, API errors) carry zero usage
            return total
    return None


def codex_tokens(rollout):
    """Tokens in a Codex rollout's context: total_tokens of the last usage record, or None when unknown."""
    with Path(rollout).open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - TAIL_BYTES))
        lines = stream.read().splitlines()
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):  # also a deeply nested line
            continue  # the first line of the tail may be cut
        payload = entry.get("payload") if isinstance(entry, dict) else None
        if not isinstance(payload, dict):
            continue
        if entry.get("type") == "token_usage_record":  # written before the tool output, so a hook sees it
            usage = payload.get("usage")
        elif entry.get("type") == "event_msg" and payload.get("type") == "token_count":  # written after the tool output
            info = payload.get("info")
            usage = info.get("last_token_usage") if isinstance(info, dict) else None
        else:
            continue
        total = usage.get("total_tokens") if isinstance(usage, dict) else None
        if isinstance(total, int) and not isinstance(total, bool) and total > 0:  # a malformed record is skipped
            return total
    return None


def antigravity_tokens(transcript):
    """Tokens in an Antigravity transcript's context after its last model call, or None when unknown."""
    with Path(transcript).open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - TAIL_BYTES))
        lines = stream.read().splitlines()
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):  # also a deeply nested line
            continue  # the first line of the tail may be cut
        counts = [entry.get(key) for key in ("input_tokens", "cache_read_tokens", "output_tokens")] \
            if isinstance(entry, dict) and "input_tokens" in entry else []
        if counts and all(isinstance(v, int) and not isinstance(v, bool) or v is None for v in counts):
            total = sum(v or 0 for v in counts)
            if total > 0:  # a malformed record is skipped
                return total
    return None


def state_file(session, agent=None):
    key = f"context-watch\0{session}" + (f"\0{agent}" if agent else "")
    name = hashlib.sha256(key.encode()).hexdigest()[:32]
    return Path(tempfile.gettempdir()) / f"agent-pack-context-{name}.json"


def read_state(path):
    try:
        data = json.loads(path.read_text())
        return {int(level) for level in data} if isinstance(data, list) else set()
    except (OSError, ValueError, TypeError):
        return set()


def write_state(path, fired):
    temporary = path.with_name(f"{path.name}.{os.getpid()}")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as stream:
            json.dump(sorted(fired), stream)
        os.replace(temporary, path)  # a parallel hook never reads a half-written file
    except OSError:
        pass


def relaunch_mode(event):
    """auto or propose when the agent may start the next session (AGENT_PACK_NEW_SESSION set and
    invocation.new_session not manual), else None."""
    if not os.environ.get("AGENT_PACK_NEW_SESSION", "").strip():
        return None
    try:  # the levels are already marked as fired: a failure here gives the manual text, never no reminder
        sys.dont_write_bytecode = True
        from new_session import session_mode  # only here: the hook runs after every tool
        mode = session_mode(Path(event.get("cwd") or os.getcwd()))
    except Exception:
        return None
    return None if mode == "manual" else mode


def subagent_context(event, session, transcript, client="claude"):
    """additionalContext telling a subagent whose context passed the threshold to wrap up, once per subagent."""
    agent = event.get("agent_id")
    if not (isinstance(agent, str) and agent):
        return None
    if client == "codex":  # a Codex subagent's transcript_path is its own rollout
        own = Path(transcript)
    else:
        base = transcript[:-len(".jsonl")] if transcript.endswith(".jsonl") else transcript
        own = Path(base) / "subagents" / f"agent-{agent}.jsonl"
    if not own.is_file():
        return None
    tokens = codex_tokens(own) if client == "codex" else used_tokens(own, sidechain=True)
    return warn_once(session, agent, tokens)


def warn_once(session, agent, tokens):
    """The subagent warning once the tokens reach the threshold, only for the first hook that claims the marker."""
    if tokens is None or tokens < subagent_threshold():
        return None
    try:  # O_EXCL: of two hooks of one subagent that overlap, only one creates the marker and warns
        os.close(os.open(state_file(session, agent), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        return None
    except OSError:
        pass  # no writable temp directory: warn without a marker, as the main session's levels do
    return partial_text(tokens)


def opencode_context(event):
    """The subagent warning for an OpenCode child session at or past the threshold, on every call (no marker)."""
    tokens = event.get("tokens")
    if not (isinstance(event.get("agent_id"), str) and event["agent_id"] and isinstance(tokens, int)
            and not isinstance(tokens, bool) and tokens >= subagent_threshold()):
        return None
    return partial_text(tokens)


def antigravity_context(event):
    """The subagent warning for an Antigravity subagent (conversationId != rootConversationId), once."""
    agent, root, transcript = (event.get(key) for key in ("conversationId", "rootConversationId", "transcriptPath"))
    if not all(isinstance(value, str) and value for value in (agent, root, transcript)) or agent == root:
        return None
    if not Path(transcript).is_file():  # before the subagent's first model call there is no transcript yet
        return None
    return warn_once(root, agent, antigravity_tokens(transcript))


def partial_text(tokens):
    return (f"Your context is at {tokens:,} tokens. If your task's final commit is already made, finish and report "
            "as usual. Otherwise finish only the step in progress and start no new exploration. Do not commit: leave the edits uncommitted, or save them as the patch your brief names. Then end with "
            "STATUS: PARTIAL and a short handoff in your final report (done, left, next "
            "step, files and branch), so the parent can start a fresh subagent with it. A read-only agent "
            "(reviewer, explorer) ends with its findings so far and what it did not cover.")


def context(event, client="claude"):
    """additionalContext for this event, or None; records the levels already named."""
    if os.environ.get("AGENT_PACK_CONTEXT_WATCH") == "0":
        return None
    if client == "opencode":  # subagents only, from the pack's OpenCode plugin
        return opencode_context(event)
    if client == "antigravity":  # subagents only, from the generated .agents/hooks.json
        return antigravity_context(event)
    session, transcript = event.get("session_id"), event.get("transcript_path")
    if not (isinstance(session, str) and session and isinstance(transcript, str) and transcript):
        return None
    if event.get("agent_id") or client == "codex":  # Codex: subagents only
        return subagent_context(event, session, transcript, client)
    tokens = used_tokens(transcript)
    if tokens is None:
        return None
    size, marks = window(), levels()
    percent = tokens * 100 / size
    state = state_file(session)
    fired = read_state(state)
    if percent < marks[0]:
        if fired:
            write_state(state, set())
        return None
    reached = [level for level in marks if percent >= level and level not in fired]
    if not reached:
        return None
    write_state(state, fired | set(reached))
    size_note = f"Context is at about {percent:.0f} % ({tokens:,} of {size:,} tokens). "
    mode = relaunch_mode(event)
    run = ("ask the person in one line whether to start the next session and, after their yes, run python3 -B "
           "scripts/new_session.py --handoff <file> --confirmed" if mode == "propose"
           else "start the next session with python3 -B scripts/new_session.py --handoff <file>")
    if max(reached) == marks[0]:
        if mode:
            return (size_note + "If the current task is finished (e.g. its PR merged) and nothing is in flight (no "
                    "running subagents or background shell tasks, no wait on CI or a merge), update the session's "
                    f"handoff (/ap-handoff), then {run} (invocation.new_session is {mode}; it refuses while work still runs and "
                    "closes this session only in Claude Code, unless renamed). Mid-task, go on; at the next such point update the handoff first.")
        return (size_note + "If the current task is finished (e.g. its PR merged), update the session's handoff "
                "(/ap-handoff) and suggest the person run /clear or start a new session from its Resume text; "
                "mid-task, go on.")
    text = (size_note + "Per /ap-handoff, write or update the session's handoff now: update the file this session "
            "already wrote today in docs/agent-memory/sessions/, never another session's. Say so in one line. "
            "From now on start no new work (no new task, subagent, background run, review, cross-check or pull "
            "request): finish only the step in progress (such as the commit or pull request already started) and "
            "wait for the work already running. Once nothing is in flight, update that handoff again (Work in "
            "flight None., current Resume text), then ")
    return text + (f"{run}." if mode else "tell the person in one line that the session stopped at a clean point "
                                          "and the next one starts from the handoff's Resume text.")


def main():
    if sys.argv[1:] not in (["--hook"], *(["--hook", "--client", c] for c in ("codex", "opencode", "antigravity"))):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    output = {}
    try:
        event = json.loads(sys.stdin.read() or "{}")
        client = sys.argv[3] if len(sys.argv) == 4 else "claude"
        text = context(event, client) if isinstance(event, dict) else None
        if text and client == "antigravity":  # parsed strictly as PreInvocationHookResult: no other keys
            output = {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
        elif text:
            name = event.get("hook_event_name") or "PostToolUse"
            output = {"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}
    except Exception:  # a hook must never block the agent
        output = {}
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
