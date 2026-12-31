#!/usr/bin/env python3
"""Claude Code, Codex, OpenCode and Antigravity hook: ask the agent to write or update its handoff when the context fills up.

The pack's .claude/settings.json calls it on PostToolUse (every tool) and UserPromptSubmit. It reads
the usage of the last main-conversation reply in the session's transcript (input, cache read, cache
creation and output tokens: what the context holds now; synthetic replies with no usage are skipped) and compares it with the context window. When
the context first reaches a level of context.handoff_at_percent (default 40 and 45), the agent
gets added context. In clear mode the first mark prepares a handoff and the second mark finishes only the
active step, waits for running work, and prepares /clear with automatic Resume loading. Existing projects
without a transition retain the new-session launcher rules (AGENT_PACK_NEW_SESSION, invocation.new_session);
the launcher is Claude Code's, so Codex, OpenCode and Antigravity are asked to give the user the handoff's Resume text.
Each level is named once per session; when the context drops below the lowest level again (after
a compaction), the levels start over. State: a 0600 file in the temp directory.

The window is context.window_tokens (default 400000); the transcript does not record it. The settings are in the context
object of config/agent-pack.json; AGENT_PACK_CONTEXT_WINDOW, AGENT_PACK_HANDOFF_AT (such as "40,50") and
AGENT_PACK_SUBAGENT_HANDOFF_AT in the environment, such as the env of ~/.claude/settings.json, override them.
AGENT_PACK_CONTEXT_WATCH=0 turns the hook off, subagents included.
A hook event inside a Claude Code subagent (agent_id in the input) is checked on its own: its tokens come from
<transcript_path without .jsonl>/subagents/agent-<agent_id>.jsonl, and once the count reaches
context.subagent_handoff_at_tokens (default 200000) the subagent is told to
finish the step in progress without committing, and end with STATUS: PARTIAL and a handoff so the parent can
start a fresh subagent on the uncommitted edits. Named once per subagent (a marker keyed by session and agent,
created with O_EXCL so overlapping hooks warn once), apart from the main session's levels; OpenCode has no marker, so
its subagents are told on every call from there on.
Codex, OpenCode and Antigravity use the same subagent handling and use the main thresholds with the clear
and new_session transitions. Codex reads its rollout, OpenCode passes latest assistant usage from its plugin, and Antigravity reads
the transcript during PreInvocation. A short user continuation phrase identifies the exact handoff in a
fresh conversation. Pack-launched headless tasks keep only subagent warnings on these three clients.
The hook never blocks: on any problem it prints {} and exits 0.

Usage:
  python3 scripts/context_watch.py --hook [--client codex|opencode|antigravity]   # stdin: the hook's JSON input
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WINDOW = 400_000
DEFAULT_LEVELS = (40, 45)
DEFAULT_SUBAGENT_AT = 200_000
TAIL_BYTES = 4 * 1024 * 1024
LOCK_WAIT = 1.0  # seconds a hook waits for a parallel one to write the state


def context_settings(config: dict[str, Any]) -> tuple[int, tuple[int, ...], int]:
    """(window, levels, subagent threshold) of the context object of config/agent-pack.json; raises ValueError."""
    context = config.get("context", {})
    if context.get("transition", "new_session") not in ("clear", "auto_clear", "new_session", "manual"):
        raise ValueError("context.transition must be clear, auto_clear, new_session or manual")
    size = context.get("window_tokens", DEFAULT_WINDOW)
    marks = context.get("handoff_at_percent", list(DEFAULT_LEVELS))
    subagent = context.get("subagent_handoff_at_tokens", DEFAULT_SUBAGENT_AT)
    for key, value in (("window_tokens", size), ("subagent_handoff_at_tokens", subagent)):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"context.{key} is a whole number above 0")
    if not isinstance(marks, list) or not marks or not all(
            isinstance(mark, int) and not isinstance(mark, bool) and 0 < mark < 100 for mark in marks):
        raise ValueError("context.handoff_at_percent is a list of whole numbers above 0 and below 100")
    return size, tuple(sorted(set(marks))), subagent


def settings(root: Path | None = None) -> tuple[int, tuple[int, ...], int]:
    """context_settings of root's config; the defaults when it is missing or invalid (the sync names the error)."""
    try:
        return context_settings(json.loads(((root or ROOT) / "config/agent-pack.json").read_text(encoding="utf-8")))
    except (OSError, ValueError, AttributeError):
        return DEFAULT_WINDOW, DEFAULT_LEVELS, DEFAULT_SUBAGENT_AT


def configured_transition(root: Path) -> str:
    """context.transition as written ("new_session" when absent); "manual" when the config is unreadable or invalid."""
    try:
        config = json.loads((root / "config/agent-pack.json").read_text(encoding="utf-8"))
        context_settings(config)
        return config.get("context", {}).get("transition", "new_session")
    except (OSError, ValueError, AttributeError):
        return "manual"


def transition(root: Path) -> str:
    """The project’s main Claude Code transition; existing projects keep launcher behavior. auto_clear is the clear
    workflow plus the tmux sender of scripts/auto_clear.py, so it reads as clear here."""
    found = configured_transition(root)
    return "clear" if found == "auto_clear" else found


def auto_clear(root: Path) -> bool:
    """True when the project chose context.transition auto_clear (mode 1: /clear and Continue sent by the pack)."""
    return configured_transition(root) == "auto_clear"


def matches_clear(matcher: object) -> bool:
    if not isinstance(matcher, str):
        return False
    try:
        return matcher in ('', '*') or re.fullmatch(matcher, 'clear') is not None
    except re.error:
        return False


def missing_clear_hooks(root: Path) -> list[str]:
    try:
        raw = json.loads((root / '.claude/settings.json').read_text(encoding='utf-8')).get('hooks', {})
    except (OSError, ValueError, AttributeError):
        raw = {}
    missing: list[str] = []
    for event in ('SessionEnd', 'SessionStart'):
        groups = raw.get(event, []) if isinstance(raw, dict) else []
        if not any(isinstance(group, dict) and matches_clear(group.get('matcher', ''))
                   and isinstance(group.get('hooks'), list)
                   and any(isinstance(hook, dict) and hook.get('type') == 'command'
                           and isinstance(hook.get('command'), str)
                           and 'scripts/clear_handoff.py' in hook['command'] and '--hook' in hook['command']
                           and not hook.get('async') for hook in group['hooks'])
                   for group in (groups if isinstance(groups, list) else [])):
            missing.append(event)
    return missing


def from_env(name: str) -> int | None:
    """A whole number above 0 from the environment, or None when it is unset or invalid."""
    try:
        value = int(os.environ.get(name, ""))
    except ValueError:
        return None
    return value if value > 0 else None


def window(root: Path | None = None) -> int:
    return from_env("AGENT_PACK_CONTEXT_WINDOW") or settings(root)[0]


def subagent_threshold() -> int:
    return from_env("AGENT_PACK_SUBAGENT_HANDOFF_AT") or settings()[2]


def levels() -> tuple[int, ...]:
    try:
        found = sorted({int(part) for part in os.environ.get("AGENT_PACK_HANDOFF_AT", "").split(",") if part.strip()})
    except ValueError:
        found = []
    return tuple(level for level in found if 0 < level < 100) or settings()[1]


def used_tokens(transcript: str | Path, sidechain: bool = False) -> int | None:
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


def codex_tokens(rollout: str | Path) -> int | None:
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


def antigravity_tokens(transcript: str | Path) -> int | None:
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


def state_file(session: str, agent: str | None = None) -> Path:
    key = f"context-watch\0{session}" + (f"\0{agent}" if agent else "")
    name = hashlib.sha256(key.encode()).hexdigest()[:32]
    return Path(tempfile.gettempdir()) / f"agent-pack-context-{name}.json"


def read_state(path: Path) -> set[int]:
    try:
        data = json.loads(path.read_text())
        return {int(level) for level in data} if isinstance(data, list) else set()
    except (OSError, ValueError, TypeError):
        return set()


def write_state(path: Path, fired: set[int]) -> None:
    temporary = path.with_name(f"{path.name}.{os.getpid()}")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as stream:
            json.dump(sorted(fired), stream)
        os.replace(temporary, path)  # a parallel hook never reads a half-written file
    except OSError:
        pass


@contextlib.contextmanager
def state_lock(path: Path) -> Iterator[None]:
    """One hook of a session at a time reads and writes its state. Without the lock after LOCK_WAIT, or without a
    writable temp directory, the hook goes on: a level named twice is better than one never named."""
    try:
        descriptor = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        yield
        return
    try:
        end = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= end:
                    break
                time.sleep(0.01)
        yield
    finally:
        os.close(descriptor)


def relaunch_mode(event: dict[str, Any]) -> str | None:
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


def subagent_context(event: dict[str, Any], session: str, transcript: str, client: str = "claude") -> str | None:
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


def warn_once(session: str, agent: str, tokens: int | None) -> str | None:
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


def opencode_context(event: dict[str, Any]) -> str | None:
    """The subagent warning for an OpenCode child session at or past the threshold, on every call (no marker)."""
    tokens = event.get("tokens")
    if not (isinstance(event.get("agent_id"), str) and event["agent_id"] and isinstance(tokens, int)
            and not isinstance(tokens, bool) and tokens >= subagent_threshold()):
        return None
    return partial_text(tokens)


def antigravity_context(event: dict[str, Any]) -> str | None:
    """Read the context of a root or child conversation from its own transcript."""
    agent: Any
    root: Any
    transcript: Any
    agent, root, transcript = (event.get(key) for key in ("conversationId", "rootConversationId", "transcriptPath"))
    if not all(isinstance(value, str) and value for value in (agent, root, transcript)):
        return None
    tokens = antigravity_tokens(transcript) if Path(transcript).is_file() else None
    if agent != root:
        return warn_once(root, agent, tokens)
    if tokens is None and event.get("invocationNum") == 0:
        if text := load_continuation(event.get("cwd"), "antigravity", agent, event.get("lastUserInput")):
            return text
    return main_context(event, "antigravity", agent, tokens)


def partial_text(tokens: int) -> str:
    return (f"Your context is at {tokens:,} tokens. If your task's final commit is already made, finish and report "
            "as usual. Otherwise finish only the step in progress and start no new exploration. Do not commit: leave the edits uncommitted, or save them as the patch your brief names. Then end with "
            "STATUS: PARTIAL and a short handoff in your final report (done, left, next "
            "step, files and branch), so the parent can start a fresh subagent with it. A read-only agent "
            "(reviewer, explorer) ends with its findings so far and what it did not cover.")


def load_continuation(cwd: Any, client: str, session: Any, prompt: object) -> str | None:
    # The reader imports the watcher's configuration. Load it only for a possible continuation.
    if (os.environ.get("AGENT_PACK_CONTEXT_HEADLESS") != "1" and isinstance(prompt, str)
            and prompt.strip().lower().startswith("continue ap-")):
        from clear_handoff import claim_continuation
        return claim_continuation(cwd, client, session, prompt)
    return None


def context(event: dict[str, Any], client: str = "claude") -> str | None:
    """additionalContext for this event, or None; records the levels already named."""
    if os.environ.get("AGENT_PACK_CONTEXT_WATCH") == "0":
        return None
    if client == "opencode":
        if event.get("agent_id"):
            return opencode_context(event)
        session = event.get("session_id")
        if event.get("hook_event_name") == "UserPromptSubmit":
            return load_continuation(event.get("cwd"), client, session, event.get("prompt"))
        return main_context(event, client, session, event.get("tokens"))
    if client == "antigravity":
        return antigravity_context(event)
    session, transcript = event.get("session_id"), event.get("transcript_path")
    if not (isinstance(session, str) and session and isinstance(transcript, str) and transcript):
        return None
    if event.get("agent_id"):
        return subagent_context(event, session, transcript, client)
    if client == "codex":
        tokens = codex_tokens(transcript) if Path(transcript).is_file() else None
        if tokens is None and event.get("hook_event_name") == "UserPromptSubmit":
            return load_continuation(event.get("cwd"), client, session, event.get("prompt"))
    else:
        tokens = used_tokens(transcript)
    return main_context(event, client, session, tokens)


def main_context(event: dict[str, Any], client: str, session: object, tokens: object) -> str | None:
    if not isinstance(session, str) or not session or type(tokens) is not int or tokens <= 0:
        return None
    strategy = transition(ROOT)
    if client != "claude" and (strategy not in ("clear", "new_session")
                               or os.environ.get("AGENT_PACK_CONTEXT_HEADLESS") == "1"):
        return None
    size, marks = window(), levels()
    percent = tokens * 100 / size
    state = state_file(session if client == "claude" else f"{client}:{ROOT}:{session}")
    with state_lock(state):
        fired = read_state(state)
        if percent < marks[0]:
            if fired:
                write_state(state, set())
            return None
        reached = [level for level in marks if percent >= level and level not in fired]
        if not reached:
            return None
        write_state(state, fired | set(reached))
    first = len(marks) > 1 and max(reached) == marks[0]  # a single mark is the last one: it asks for the handoff now
    size_note = f"Context is at about {percent:.0f} % ({tokens:,} of {size:,} tokens). "
    if strategy == "clear" and first:
        return (size_note + "Prepare or update the session handoff (/ap-handoff). Continue the current work; "
                "the clear transition is requested at the next threshold.")
    # scripts/new_session.py starts and closes Claude Code sessions only, and the reset command differs per client:
    # with new_session the others get neither, only the Resume text for the user (user decision 2026-12-30).
    by_hand = client != "claude" and strategy == "new_session"
    resume = "the handoff's Resume text (python3 -B scripts/sessions.py resume <handoff file>)"
    if by_hand and first:
        return (size_note + "If the current task is finished (e.g. its PR merged), update the session's handoff "
                f"(/ap-handoff) and give the person {resume} to start a new session with; mid-task, go on.")
    mode = relaunch_mode(event) if strategy == "new_session" and not by_hand else None
    run = ("ask the person in one line whether to start the next session and, after their yes, run python3 -B "
           "scripts/new_session.py --handoff <file> --confirmed" if mode == "propose"
           else "start the next session with python3 -B scripts/new_session.py --handoff <file>")
    if strategy != "clear" and first:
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
    if strategy == "clear":
        if client != "claude":
            # These IDs come from native hook metadata, never from prompt text.
            if re.fullmatch(r"[a-zA-Z0-9_-]+", session) is None:
                return text + "give the user the Resume fallback."
            return (text + "verify the client's running tasks are settled, then run python3 -B "
                    f"scripts/clear_handoff.py --arm <handoff file> --client {client} --session {session}. "
                    "Give the exact reset command and short continuation phrase printed by the script. "
                    "Skip printing Resume unless arming fails.")
        if auto_clear(ROOT):
            return (text + "verify /tasks, then run python3 -B scripts/clear_handoff.py --arm <handoff file>. "
                    "Follow the message the script prints. If it says the Stop hook clears and continues in tmux, say "
                    "in one line that the session clears itself when this turn ends (context.transition auto_clear, "
                    "tmux only) and end the turn at once. If it says to run /clear, tell the user to run /clear and "
                    "then send Continue. If a later Stop hook line says auto_clear refused, tell the user the same. "
                    "Skip printing the Resume text. "
                    "If arming fails, give the named handoff and Resume fallback.")
        return (text + "verify /tasks, then run python3 -B scripts/clear_handoff.py --arm <handoff file>. "
                "If armed, tell the user to run /clear and then send Continue. Skip printing the Resume text. "
                "If arming fails, give the named handoff and Resume fallback.")
    if by_hand:
        return (text + "tell the person in one line that the session stopped at a clean point and end the reply "
                f"with {resume}, from which they start the next session.")
    return text + (f"{run}." if mode else "tell the person in one line that the session stopped at a clean point "
                                          "and the next one starts from the handoff's Resume text.")


def main() -> int:
    if sys.argv[1:] not in (["--hook"], *(["--hook", "--client", c] for c in ("codex", "opencode", "antigravity"))):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    output: dict[str, Any] = {}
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
