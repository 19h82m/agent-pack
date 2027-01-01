#!/usr/bin/env python3
"""/ap-day: run the start or end of the day as an ordered list of steps, one status line each.

No logic of its own: every step runs an existing pack script (or a project's own command from config/tracker.json
"day") and prints `OK`, `WARN` or `SKIP` with a short detail. A failing step never stops the others. Exit code: 0 no
WARN, 1 a WARN, 2 a usage or config error. Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import sessions

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
DEFAULTS: dict[str, list[Any]] = {
    "start": ["sync", "whats-left", "dupes", "stale-claims", "worktrees", "models"],
    "end": ["outbox", "worktrees --clean", "archive-handoffs", "handoff"],
}
TIMEOUT = 300
SYNC_TIMEOUT = 600
DESTRUCTIVE = ("worktrees --clean", "archive-handoffs")  # steps that remove or move things: only with --yes --expect

Runner = Callable[[list[str], Path, int, str | None], tuple[int, str, str]]
Fetch = Callable[[str, dict[str, str]], str]
# The minor is one or two digits not followed by another: `claude-sonnet-4-20250514` has a date, not a minor 20.
CLAUDE_ID = re.compile(r"claude-(opus|sonnet|haiku|fable)-(\d+)(?:-(\d{1,2})(?!\d))?")
PAGES = 20  # Models API pages read at most
MODELS_API = "https://api.anthropic.com/v1/models?limit=100"
MODELS_PAGE = "https://platform.claude.com/docs/en/models/overview.md"
LISTINGS = {"codex": ["codex", "debug", "models"], "antigravity": ["agy", "models"], "opencode": ["opencode", "models"]}
Result = tuple[str, str, list[str]]  # status (OK, WARN, SKIP), detail, extra lines printed below the status line


def fetch_text(url: str, headers: dict[str, str]) -> str:
    """GET a URL (standard library, 20 s). Raises OSError or ValueError. The tests replace this."""
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "agent-pack", **headers}), timeout=20) as response:
        return str(response.read().decode("utf-8", errors="replace"))


class Timeout(Exception):
    pass


def run_command(argv: list[str], cwd: Path, timeout: int, stdin: str | None = None) -> tuple[int, str, str]:
    """Run one command without a shell; (exit code, stdout, stderr). Raises Timeout. The tests replace this."""
    try:
        done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, input=stdin, check=False)
    except subprocess.TimeoutExpired:
        raise Timeout(f"no answer in {timeout} s") from None
    except OSError as error:
        return 127, "", str(error)
    return done.returncode, done.stdout, done.stderr


def version(found: re.Match[str]) -> tuple[int, int]:
    """(major, minor) of a CLAUDE_ID match; a minor that is missing (`claude-opus-4-20250514`) is 0."""
    return int(found.group(2)), int(found.group(3) or 0)


def last_line(*texts: str) -> str:
    for text in texts:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if lines:
            return lines[-1]
    return ""


class Day:
    def __init__(self, root: Path, yes: bool, runner: Runner, fetch: Fetch = fetch_text,
                 env: dict[str, str] | None = None, expect: str | None = None, mode: str = "end") -> None:
        self.root, self.yes, self.runner, self.fetch = root, yes, runner, fetch
        self.expect, self.mode = expect, mode
        self.env = dict(os.environ) if env is None else env
        self.cache: dict[tuple[str, ...], tuple[int, str, str]] = {}
        self.steps: dict[str, Callable[[], Result]] = {
            "sync": self.sync, "whats-left": self.whats_left, "dupes": self.dupes, "stale-claims": self.stale_claims,
            "worktrees": self.worktrees, "models": self.models, "worktrees --clean": self.worktrees_clean, "outbox": self.outbox,
            "archive-handoffs": self.archive, "handoff": self.handoff,
        }

    def run(self, script: str, *args: str, timeout: int = TIMEOUT, stdin: str | None = None) -> tuple[int, str, str]:
        return self.runner([sys.executable, "-B", str(SCRIPTS / script), "--root", str(self.root), *args], self.root,
                           timeout, stdin)

    def whats_left_output(self) -> tuple[int, str, str]:
        key = ("whats-left",)
        if key not in self.cache:
            self.cache[key] = self.run("search_index.py", "whats-left", "--no-save")  # leaves the snapshot of a later /ap-whats-left alone
        return self.cache[key]

    def sync(self) -> Result:
        code, out, err = self.run("search_index.py", "index", timeout=SYNC_TIMEOUT)
        footer = [line for line in out.splitlines() if line.startswith("#")]
        if code != 0:
            return "WARN", f"index failed (exit {code}): {last_line(err, out)}", []
        return "OK", (footer[-1].lstrip("# ").strip() if footer else "index synced"), []

    def whats_left(self) -> Result:
        code, out, err = self.whats_left_output()
        if code != 0:
            return "WARN", f"whats-left failed (exit {code}): {last_line(err, out)}", []
        blocks = [line for line in out.splitlines() if line.startswith("## ")]
        body = [line for line in out.splitlines() if line.strip()]
        return "OK", f"{len(blocks)} block(s)" if blocks else "nothing to report", body

    def stale_claims(self) -> Result:
        code, out, err = self.whats_left_output()
        if code != 0:
            return "WARN", f"whats-left failed (exit {code}): {last_line(err, out)}", []
        lines: list[str] = []
        inside = False
        for line in out.splitlines():
            if line.startswith("## "):
                inside = line.startswith("## Stale work")
            elif inside and line.strip() and not re.match(r"… \d+ more", line):  # block() prints "… N more, --full" last
                lines.append(line)
        if lines:
            return "WARN", f"{len(lines)} stale item(s)", lines
        return "OK", "no stale work", []

    def dupes(self) -> Result:
        code, out, err = self.run("search_index.py", "tasks", "--state", "open", "--format", "json", "--limit", "1000")
        if code != 0:
            return "WARN", f"tasks failed (exit {code}): {last_line(err, out)}", []
        try:
            issues = {str(row["ref"]): " ".join(str(row["title"]).split()) for row in json.loads(out)}
        except (ValueError, KeyError, TypeError):
            return "WARN", "tasks printed no JSON list of issues", []
        if len(issues) < 2:
            return "OK", f"{len(issues)} open issue(s), nothing to compare", []
        titles = "\n".join(issues.values()) + "\n"
        code, out, err = self.run("search_index.py", "dupes", "--titles-file", "-", "--json", "--state", "open",
                                  stdin=titles)
        if code != 0:
            return "WARN", f"dupes failed (exit {code}): {last_line(err, out)}", []
        try:
            found = json.loads(out)
        except ValueError:
            return "WARN", "dupes printed no JSON", []
        by_title = {title: ref for ref, title in issues.items()}
        pairs: dict[tuple[str, str], str] = {}
        for entry in found:
            own = by_title.get(entry.get("title", ""))
            for match in entry.get("matches", []):
                other = match["ref"]
                if own and other != own and other in issues:
                    pairs[tuple(sorted((own, other)))] = match["title"]  # type: ignore[assignment]
        if not pairs:
            return "OK", f"{len(issues)} open issues, no matching titles", []
        lines = [f"- {a} and {b}: {issues[a][:60]} / {issues[b][:60]}" for a, b in sorted(pairs)]
        return "WARN", f"{len(pairs)} pair(s) of open issues with matching titles", lines

    def worktrees(self) -> Result:
        code, out, err = self.run("worktrees.py")
        if code != 0:
            return "WARN", f"worktrees failed (exit {code}): {last_line(err, out)}", []
        flagged = []
        for line in out.splitlines():  # worktrees.describe(): `/path  [branch]  (kind, dirty, merged, ..., upstream-gone)`
            fields = re.search(r"\(([^()]*)\)\s*$", line) if line.startswith("/") else None
            if fields and {"dirty", "merged", "upstream-gone"} & {part.strip() for part in fields.group(1).split(",")}:
                flagged.append(line)
        if flagged:
            return "WARN", f"{len(flagged)} worktree(s) merged, with an upstream gone or with uncommitted changes", flagged
        return "OK", "no merged, upstream-gone or dirty worktree", []

    def pinned_models(self) -> list[tuple[str, str, str]]:
        """(where, client, model) for every model set in config/agent-pack.json, agents.json and cross-check.json."""
        found: list[tuple[str, str, str]] = []

        def load(name: str) -> dict[str, Any]:
            try:
                data = json.loads((self.root / "config" / name).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
            return data if isinstance(data, dict) else {}

        def add(where: str, client: str, entry: Any) -> None:
            if isinstance(entry, dict) and isinstance(entry.get("model"), str) and entry["model"]:
                found.append((where, client, entry["model"]))

        pack = load("agent-pack.json")
        for agent, spec in (pack.get("agents") or {}).items():
            for client, entry in ((spec or {}).get("models") or {}).items():
                add(f"config/agent-pack.json {agent}", client, entry)
        side = load("agents.json")
        for client, entry in (side.get("clients") or {}).items():
            add("config/agents.json clients", client, entry)
        for step, spec in (side.get("steps") or {}).items():
            for client, entry in ((spec or {}).get("clients") or {}).items() if isinstance(spec, dict) else ():
                add(f"config/agents.json {step}", client, entry)
        cross = load("cross-check.json")
        for client in ("claude", "codex", "antigravity", "opencode"):
            add("config/cross-check.json", client, cross.get(client))
        return found

    def newest_claude(self) -> dict[str, tuple[int, int]]:
        """Newest (major, minor) per family: the Models API with ANTHROPIC_API_KEY set, else the public models page."""
        newest: dict[str, tuple[int, int]] = {}
        key = self.env.get("ANTHROPIC_API_KEY")
        if key:
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
            created: dict[str, str] = {}
            url, after = MODELS_API, ""
            for _ in range(PAGES):
                page = json.loads(self.fetch(url + (f"&after_id={after}" if after else ""), headers))
                for item in page.get("data", []):
                    found = CLAUDE_ID.match(str(item.get("id", "")))
                    if found and str(item.get("created_at", "")) >= created.get(found.group(1), ""):
                        created[found.group(1)] = str(item.get("created_at", ""))
                        newest[found.group(1)] = version(found)
                if not page.get("has_more") or not page.get("last_id") or str(page["last_id"]) == after:
                    break
                after = str(page["last_id"])
        else:
            for found in CLAUDE_ID.finditer(self.fetch(MODELS_PAGE, {})):
                newest[found.group(1)] = max(newest.get(found.group(1), (0, 0)), version(found))
        if not newest:
            raise ValueError('no model ID in the answer')
        return newest

    def listing(self, client: str) -> set[str] | None:
        """Model names the installed client lists (a documented read-only subcommand), or None."""
        try:
            code, out, _ = self.runner(LISTINGS[client], self.root, 20, None)
        except Timeout:
            return None
        if code != 0:
            return None
        try:
            return {str(item["slug"]) for item in json.loads(out)["models"]}
        except (ValueError, KeyError, TypeError):
            return {line.strip().rsplit("/", 1)[-1] for line in out.splitlines() if line.strip()} or None

    def models(self) -> Result:
        pinned = self.pinned_models()
        claude = [(where, model) for where, client, model in pinned if client in ("claude", "code-review")]
        pins = [(where, model) for where, model in claude if CLAUDE_ID.match(model)]
        behind: list[str] = []
        unknown: list[str] = []
        if pins:
            try:
                newest = self.newest_claude()
            except (OSError, ValueError, AttributeError) as error:
                return "SKIP", f"newest Claude models not read ({type(error).__name__}: {error})", []
            for where, model in pins:
                found = CLAUDE_ID.match(model)
                assert found
                latest = newest.get(found.group(1))
                if not latest:
                    unknown.append(f"{where} {model}: no claude-{found.group(1)} model in the list")
                elif latest > version(found):
                    behind.append(f"{where} {model} -> claude-{found.group(1)}-{latest[0]}-{latest[1]}")
        notes: list[str] = []
        for client in LISTINGS:
            values = sorted({model for _, c, model in pinned if c == client and model != "auto-free"})  # OpenCode's sentinel
            if not values:
                continue
            listed = self.listing(client)
            if listed is None:
                notes.append(f"{client}: {', '.join(values)} (no model list to compare with)")
            else:
                notes.append(f"{client}: " + ", ".join(v if v in listed else f"{v} (not in the client's model list)"
                                                         for v in values))
        if behind:
            return "WARN", f"{len(behind)} pinned model(s) behind:", behind + unknown + notes
        if unknown:
            return "SKIP", f"no newest model found for {len(unknown)} of {len(pins)} pinned", unknown + notes
        return "OK", f"Claude aliases follow Claude Code; {len(pins)} pinned up to date", notes

    def confirm(self, step: str, items: list[str], what: str) -> Result | None:
        """The gate of a destructive step: None when --yes comes with --expect of exactly this dry run's list, else the
        SKIP that shows the list as it is now and the command that covers it."""
        key = hashlib.sha256("\n".join(sorted(items)).encode()).hexdigest()[:8]
        if self.yes and self.expect == key:
            return None
        rerun = f'python3 -B scripts/day.py {self.mode} --only "{step}" --yes --expect {key}'
        why = "the list changed since the one the user saw" if self.yes and self.expect else "ID " + key
        return "SKIP", f"would {what} (list {why}; after the user's yes for exactly this list run: {rerun})", items

    def worktrees_clean(self) -> Result:
        code, out, err = self.run("worktrees.py", "--gc")  # the dry run, also before a --yes
        if code != 0:
            return "WARN", f"worktrees --gc failed (exit {code}): {last_line(err, out)}", []
        found = re.search(r"gc dry-run: (\d+) removable", out)
        if not found:
            return "OK", "nothing to remove", []
        listed = [line for line in out.splitlines() if line.startswith("  /")]
        if gate := self.confirm("worktrees --clean", listed, f"remove {found.group(1)}"):
            return gate
        code, out, err = self.run("worktrees.py", "--gc", "--yes", "--expect", self.expect or "")
        removed = [line for line in out.splitlines() if line.startswith(("removed:", "pruned:"))]
        kept = [line for line in out.splitlines() if line.startswith("kept:")]
        if code != 0:
            return "WARN", f"worktrees --gc failed (exit {code}): {last_line(err, out)}", removed + kept
        return "OK", f"removed {len(removed)}" + (f", kept {len(kept)}" if kept else ""), removed + kept

    def archive(self) -> Result:
        code, out, err = self.run("sessions.py", "archive")  # the dry run, also before a --yes
        if code != 0:
            return "WARN", f"archive failed (exit {code}): {last_line(err, out)}", []
        found = re.search(r"(\d+) handoff\(s\) to move", out)
        if not found or found.group(1) == "0":
            return "OK", "no handoff to archive", []
        listed = [line for line in out.splitlines() if line.startswith("would move ")]
        if gate := self.confirm("archive-handoffs", listed, f"move {found.group(1)} handoff(s)"):
            return gate
        code, out, err = self.run("sessions.py", "archive", "--apply", "--expect", self.expect or "")
        if code != 0:
            return "WARN", f"archive failed (exit {code}): {last_line(err, out)}", []
        return "OK", last_line(out) or "archived", [line for line in out.splitlines() if line.strip()][:-1]

    def outbox(self) -> Result:
        code, out, err = self.run("sessions.py", "outbox", "send")
        text = [line for line in (out + err).splitlines() if line.strip()]
        if code == 2 and "invalid choice" in err:
            return "SKIP", "sessions.py has no outbox subcommand yet", []
        if code == 3:
            return "WARN", "tracker unreachable, writes kept: " + (text[-1] if text else "nothing more reported"), text
        if code != 0:
            return "WARN", f"outbox send failed (exit {code}): {last_line(err, out)}", text
        if any(line.startswith("# Outbox: no tracker") for line in text):
            return "SKIP", "no tracker in this project, nothing to send", []
        held = [line for line in text if re.match(r"held \d+:", line)]
        if held:
            return "WARN", f"{len(held)} write(s) held for the user (sessions.py outbox send --held ID --yes sends one)", text
        return "OK", last_line(out) or "nothing to send", []

    def handoff(self) -> Result:
        reasons: list[str] = []
        failed: list[str] = []
        code, out, err = self.runner(["git", "status", "--porcelain"], self.root, TIMEOUT, None)
        if code != 0:
            failed.append(f"git status failed (exit {code}): {last_line(err, out)}")
        elif out.strip():
            reasons.append("uncommitted changes")
        code, out, err = self.runner(["git", "rev-list", "--count", "HEAD", "--not", "--remotes"], self.root, TIMEOUT, None)
        if code != 0:
            failed.append(f"git rev-list failed (exit {code}): {last_line(err, out)}")
        elif out.strip() not in ("", "0"):
            reasons.append(f"{out.strip()} commit(s) not on any remote")
        open_items = todays_open_items(self.root)
        if open_items:
            reasons.append(f"{open_items} open item(s) in today's handoffs")
        if reasons:
            return "WARN", "work is open (" + ", ".join(reasons + failed) + "): run the shared ap-handoff command", []
        if failed:
            return "WARN", "open work not known: " + ", ".join(failed), []
        return "OK", "no open work", []


def todays_open_items(root: Path) -> int:
    """Bullets under `## Open` in today's handoffs that name no issue (`-> #N`) and are not "None"."""
    count = 0
    today = datetime.now().strftime("%Y-%m-%d")
    for path in sorted((root / "docs/agent-memory/sessions").glob(f"{today}-*.md")):
        inside = False
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("## "):
                inside = line.strip() == "## Open"
            elif inside and line.lstrip().startswith("- "):
                item = line.lstrip()[2:].strip().rstrip(".").lower()
                if item not in ("none", "") and "-> #" not in line:
                    count += 1
    return count


def parse_config(root: Path, mode: str) -> list[dict[str, Any]]:
    """The steps of a mode from config/tracker.json "day": {name, command or None, argv}; ValueError when invalid."""
    day = sessions.tracker_config(root).get("day", {})
    if not isinstance(day, dict):
        raise ValueError(f"{sessions.TRACKER}: day must be an object with start and end lists")
    for key in day:
        if key not in DEFAULTS:
            raise ValueError(f"{sessions.TRACKER}: day has no mode {key!r} (use start or end)")
    items = day.get(mode, DEFAULTS[mode])
    if not isinstance(items, list):
        raise ValueError(f"{sessions.TRACKER}: day.{mode} must be a list")
    known = set(Day(root, False, run_command).steps)
    steps: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, str):
            name = " ".join(item.split())
            if name not in known:
                raise ValueError(f"{sessions.TRACKER}: day.{mode}: unknown step {item!r} (built in: {', '.join(sorted(known))}; "
                                 'a project command is {"name": "x", "command": ["prog", "arg"]})')
            steps.append({"name": name, "command": None})
        elif isinstance(item, dict):
            given: Any = item.get("name")
            command: Any = item.get("command")
            if not isinstance(given, str) or not given.strip():
                raise ValueError(f"{sessions.TRACKER}: day.{mode}: a step object needs a non-empty string name")
            if not (isinstance(command, list) and command and all(isinstance(part, str) and part for part in command)):
                raise ValueError(f"{sessions.TRACKER}: day.{mode}: step {given!r} needs command as a non-empty list of strings")
            steps.append({"name": " ".join(given.split()), "command": command})
        else:
            raise ValueError(f"{sessions.TRACKER}: day.{mode}: each step is a string or an object, not {item!r}")
    names = [step["name"] for step in steps]
    for name in names:
        if names.count(name) > 1:
            raise ValueError(f"{sessions.TRACKER}: day.{mode}: step {name!r} appears twice")
    return steps


def run_step(day: Day, step: dict[str, Any]) -> Result:
    try:
        if step["command"]:
            code, out, err = day.runner(step["command"], day.root, TIMEOUT, None)
            detail = last_line(out, err)
            return ("OK", detail or "done", []) if code == 0 else ("WARN", f"exit {code}: {detail}".rstrip(": "), [])
        return day.steps[step["name"]]()
    except Timeout as error:
        return "WARN", f"timeout: {error}", []
    except Exception as error:  # a step never stops the rest
        return "WARN", f"crashed: {type(error).__name__}: {error}", []


def main(argv: list[str] | None = None, runner: Runner | None = None, fetch: Fetch = fetch_text,
         env: dict[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=("start", "end"))
    parser.add_argument("--only", help="comma-separated steps of the mode's list to run, in list order")
    parser.add_argument("--yes", action="store_true", help="let the one step of --only that removes or moves things do it "
                        "(after the user's yes for the list its dry run printed)")
    parser.add_argument("--expect", metavar="ID", help="with --yes: the ID of the dry run's list the user said yes to")
    parser.add_argument("--root", type=Path, default=ROOT, help="project root (default: this repository)")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        steps = parse_config(root, args.mode)
    except ValueError as error:
        print(f"day: {error}", file=sys.stderr)
        return 2
    if args.only is not None:
        wanted = [name.strip() for name in args.only.split(",") if name.strip()]
        unknown = [name for name in wanted if name not in {step["name"] for step in steps}]
        if unknown or not wanted:
            print(f"day: unknown step {', '.join(unknown) or '(none named)'}; the {args.mode} list is: "
                  + ", ".join(step["name"] for step in steps), file=sys.stderr)
            return 2
        steps = [step for step in steps if step["name"] in wanted]
    chosen = [step["name"] for step in steps if step["name"] in DESTRUCTIVE]
    if args.yes and (args.only is None or len(steps) != 1 or len(chosen) != 1):
        print("day: --yes needs --only naming exactly one step, one of: " + ", ".join(DESTRUCTIVE), file=sys.stderr)
        return 2
    if args.expect and not (args.yes and len(chosen) == 1):
        print("day: --expect goes with --yes and --only naming exactly one of: " + ", ".join(DESTRUCTIVE), file=sys.stderr)
        return 2
    day = Day(root, args.yes, runner or run_command, fetch, env, args.expect, args.mode)
    warned = False
    for step in steps:
        status, detail, extra = run_step(day, step)
        warned = warned or status == "WARN"
        print(f"{status:<3} {step['name']}: {detail}")
        for line in extra:
            print(f"  {line}")
    return 1 if warned else 0


if __name__ == "__main__":
    raise SystemExit(main())
