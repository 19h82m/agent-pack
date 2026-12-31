#!/usr/bin/env python3
"""Synchronize Claude Code, Codex, OpenCode and Antigravity from one set of sources. Requires Python 3.11+."""
from __future__ import annotations

import argparse
import contextlib
import difflib
import hashlib
import json
import os
import posixpath
import re
import sys
import tempfile
import tomllib
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
# Imported after dont_write_bytecode so that they leave no __pycache__.
from check_memory import scoped_notes  # noqa: E402
from context_watch import context_settings  # noqa: E402
from session_guard import guard_automatic_sync, guard_settings, manager_settings  # noqa: E402
from skill_shell_guard import COMMAND_SKILL_LEAD, PACK_ALLOWED, findings as skill_shell_findings  # noqa: E402
from sync_backups import (  # noqa: E402
    BACKUPS,
    Target,
    apply_with_backup,
    check_parents,
    prune,
    rollback as restore_backup,
)

START = "<!-- BEGIN SHARED AGENT RULES -->"
END = "<!-- END SHARED AGENT RULES -->"
STATE = ".agents/agent-pack-state.json"
RULES = ".agents/rules"
MEMORY = "docs/agent-memory"
LINKS = {".claude/skills": "../.agents/skills"}
# Shell commands a readonly OpenCode agent may run without asking ("X *" also matches a bare X); the last matching
# rule wins. No rg or fd (fd -x and rg --pre run commands; OpenCode has its own grep and glob tools), and
# READONLY_SHELL_ASK asks again for a redirection and for git's --output, also abbreviated, which write files.
READONLY_SHELL = ("git status *", "git diff *", "git log *", "git show *", "python3 scripts/sync_agents.py --check *")
READONLY_SHELL_ASK = ("*>*", "*--ou*")
# The tool names that agy 1.5.17 gives a custom agent. An agent without a tools list gets neither a shell nor writing,
# and without run_command it can neither search nor list, so a readonly agent keeps it and only loses the writing tools.
ANTIGRAVITY_TOOLS = ("read_file", "edit_file", "write_file", "run_command", "manage_task", "search_web")
ANTIGRAVITY_READONLY = ("read_file", "run_command", "manage_task")
# The clients whose agent files take a subagent's `models` entry, with the efforts each takes: Claude Code's model and
# effort frontmatter, Codex's model and model_reasoning_effort keys. agy 1.5.25 drops an agent whose file names a model
# (probed 2026-12-07) and has no effort field; OpenCode subagents keep the session's model.
AGENT_EFFORTS = {"claude": ("low", "medium", "high", "xhigh", "max"),
                 "codex": ("minimal", "low", "medium", "high", "xhigh")}
UNSUPPORTED_MODELS = {
    "antigravity": "agy 1.5.25 agent files have no effort field and an agent file naming a model does not load; agy's "
                   "model and effort come from clients.antigravity of config/agents.json, passed as --model and "
                   "--effort where the pack starts agy",
    "opencode": "OpenCode subagents use the session's model; cross-check's OpenCode model is clients.opencode of "
                "config/agents.json"}
# A model id: letters, digits and . _ : / @ -, not ending in : and not a YAML word for true, false or null (it is
# written quoted anyway).
MODEL_ID = re.compile(r"(?i)(?!(?:true|false|yes|no|on|off|y|n|null)\Z)[a-z0-9][a-z0-9._:/@-]*(?<!:)")
# The generated files with one fixed name; the others match MANAGED.
CONFIGS = (".mcp.json", ".codex/config.toml", ".codex/hooks.json", "opencode.json", ".agents/mcp_config.json",
           ".agents/hooks.json")
# Codex project hooks: context thresholds and first-prompt handoff loading. Codex runs a project hook only in a
# trusted project and only after the user trusted the hook's hash (/hooks), and it has no project-root variable,
# so the command finds the root with git (user decision 2026-12-12; live test with Codex 0.177.3, 2026-12-13).
# Codex also ran it from ~/.codex/memories, a git repository of its own, around spawn_agent and wait_agent (live
# test 2026-12-14): outside a git repository or where its root has no scripts/context_watch.py the command
# prints {} instead of an error.
def codex_hook(script: str) -> dict[str, Any]:
    return {"type": "command", "timeout": 10,
            "command": f'r="$(git rev-parse --show-toplevel 2>/dev/null)" && [ -f "$r/scripts/{script}" ] '
                       f'&& exec python3 "$r/scripts/{script}" --hook --client codex; echo "{{}}"'}


CODEX_CONTEXT = {"hooks": [codex_hook("context_watch.py")]}
CODEX_HOOKS = {"hooks": {
    "PreToolUse": [{"matcher": "^(Bash|apply_patch)$", "hooks": [codex_hook("session_guard.py")]},
                   {"matcher": "^Bash$", "hooks": [codex_hook("irreversible_guard.py")]}],
    **{event: [CODEX_CONTEXT] for event in ("PostToolUse", "UserPromptSubmit")}}}
# A legacy .codex/hooks.json (older packs, or Codex importing Claude settings) holds a pack hook command as the Claude
# settings write it, python3 "${CLAUDE_PROJECT_DIR}/scripts/<script>.py" ...; a project's own hook that merely mentions
# the variable or the path is not one.
PACK_CLAUDE_HOOK = re.compile(r'\s*python3 "\$\{CLAUDE_PROJECT_DIR\}/scripts/(?:sync_agents|context_watch|clear_handoff'
                              r'|bootstrap_claude_memory|note_context|session_guard|agent_model_guard|irreversible_guard|skill_shell_guard'
                              r'|output_redact|notify|run_usage)\.py"(?:\s|$)')


def commands(value: Any) -> list[str]:
    """Every command string in a hook configuration."""
    if isinstance(value, dict):
        return [c for k, v in value.items() for c in ([v] if k == 'command' and isinstance(v, str) else commands(v))]
    return [c for item in value for c in commands(item)] if isinstance(value, list) else []


def legacy_codex_hook(text: str) -> bool:
    """True when a .codex/hooks.json text runs one of the pack's Claude hook scripts via CLAUDE_PROJECT_DIR."""
    try:
        data = json.loads(text)
    except ValueError:
        return False
    return any(PACK_CLAUDE_HOOK.match(command) for command in commands(data))


# Antigravity workspace hooks: context thresholds and first-prompt loading before model calls, and the irreversible-action
# gate before run_command (its PreToolUse input and result as the hooks reference built into agy documents them; not
# live-tested). agy runs a hook command with sh -c in the folder that holds hooks.json (.agents/), so the script is one
# level up; elsewhere the command prints {} (agy 1.5.30, live test 2026-12-14).
ANTIGRAVITY_HOOKS = {"agent-pack-context": {"PreInvocation": [{
    "type": "command", "timeout": 10,
    "command": '[ -f ../scripts/context_watch.py ] && exec python3 ../scripts/context_watch.py --hook --client '
               'antigravity; echo "{}"'}]},
    "agent-pack-irreversible-guard": {"PreToolUse": [{"matcher": "run_command", "hooks": [{
        "type": "command", "timeout": 10,
        "command": '[ -f ../scripts/irreversible_guard.py ] && exec python3 ../scripts/irreversible_guard.py --hook '
                   '--client antigravity; echo "{}"'}]}]}}
MANAGED = re.compile(r"(?:\.claude/agents/[a-z][a-z0-9-]*\.md|\.opencode/agents/[a-z][a-z0-9-]*\.md|\.codex/agents/[a-z][a-z0-9-]*\.toml"
                     r"|\.agents/agents/[a-z][a-z0-9-]*\.md|\.agents/skills/[a-z0-9-]+/(?:SKILL\.md|agents/openai\.yaml))")
LOCK = "config/agent-pack.lock.json"
# This pack no longer migrates a Cursor-era layout or a lock that a pack before 0.97.0 wrote; pack 0.99 is the last that
# does. Sync refuses only the layout; it reads the lock just to choose the advice. Bootstrap and doctor refuse the lock.
SUPPORTED_LOCK = (0, 97, 0)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def json_text(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def toml_value(value: Any) -> str:
    # Keep non-BMP characters literal; TOML also requires DEL to be escaped.
    return json.dumps(value, ensure_ascii=False).replace('\x7f', r'\u007f')


def mcp_configs(servers: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]:
    claude: dict[str, Any] = {}
    opencode: dict[str, Any] = {}
    antigravity: dict[str, Any] = {}
    codex: list[str] = []
    for name, server in sorted(servers.items()):
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
            raise ValueError(f"Invalid MCP name: {name}")
        if not isinstance(server, dict):
            raise ValueError(f"{name}: MCP entry must be an object")
        if set(server) - {"command", "args", "url", "env", "headers", "antigravity"}:
            raise ValueError(f"{name}: unsupported MCP fields")
        if not isinstance(server.get("antigravity", False), bool):
            raise ValueError(f"{name}: antigravity must be true or false")
        local = "command" in server
        if local == ("url" in server):
            raise ValueError(f"{name}: specify command or url, exclusively")
        if (local and "headers" in server) or (not local and ("env" in server or "args" in server)):
            raise ValueError(f"{name}: headers are remote-only; env/args are local-only")
        def convert(value: Any, target: str, name: str = name) -> Any:
            if isinstance(value, dict) and set(value) == {"env"}:
                key = value["env"]
                if not isinstance(key, str) or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key):
                    raise ValueError(f"{name}: invalid environment variable")
                return {"claude": "$" + "{" + key + "}", "opencode": "{env:" + key + "}"}[target]
            if not isinstance(value, str) or "$" + "{" in value or "{env:" in value:
                raise ValueError(f"{name}: use strings or structural env references")
            return value
        key = "command" if local else "url"
        if not isinstance(server[key], str) or not server[key]:
            raise ValueError(f"{name}: {key} must be a nonempty string")
        args = server.get("args", [])
        if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
            raise ValueError(f"{name}: args must be a string array")
        section = [f"[mcp_servers.{toml_value(name)}]"]
        if local:
            claude[name] = {"command": server[key], "args": args}
            opencode[name] = {"type": "local", "command": [server[key], *args]}
            antigravity[name] = {"command": server[key], "args": args}
            section += ["command = " + toml_value(server[key]), "args = " + toml_value(args)]
        else:
            claude[name] = {"type": "http", "url": server[key]}
            opencode[name] = {"type": "remote", "url": server[key]}
            antigravity[name] = {"serverUrl": server[key]}
            section += ["url = " + toml_value(server[key])]
        field = "env" if local else "headers"
        values = server.get(field, {})
        if not isinstance(values, dict):
            raise ValueError(f"{name}: {field} must be an object")
        if values:
            claude[name][field] = {k: convert(v, "claude") for k, v in values.items()}
            opencode[name]["environment" if local else "headers"] = {k: convert(v, "opencode") for k, v in values.items()}
            literals: dict[str, Any] = {}
            refs: dict[str, Any] = {}
            for k, value in values.items():
                if isinstance(value, dict):
                    if local and value["env"] != k:
                        raise ValueError(f"{name}: Codex stdio env references must retain the variable name")
                    refs[k] = value["env"]
                else:
                    literals[k] = value
            # Antigravity expands no variables: a stdio server inherits a referenced one, a remote one cannot get it.
            if refs and not local:
                del antigravity[name]
            elif literals:
                antigravity[name][field] = literals
            if local and refs:
                section += ["env_vars = " + toml_value(list(refs.values()))]
            for table, mapping in [("env" if local else "http_headers", literals), ("env_http_headers", refs if not local else {})]:
                if mapping:
                    section += [f"[mcp_servers.{toml_value(name)}.{table}]"]
                    section += [toml_value(k) + " = " + toml_value(v) for k, v in mapping.items()]
        # agy starts every server of its file, also in a project that is not trusted and also one with "disabled": true.
        if not server.get("antigravity"):
            antigravity.pop(name, None)
        codex += section + [""]
    return claude, opencode, antigravity, "\n".join(codex)


def antigravity_skipped(servers: dict[str, Any]) -> list[str]:
    """The MCP servers chosen for Antigravity that it cannot use: their headers refer to environment variables, which it
    does not expand."""
    return sorted(name for name, server in servers.items()
                  if server.get("antigravity") and any(isinstance(value, dict) for value in server.get("headers", {}).values()))


def rule(action: str, resource: str, effect: str) -> dict[str, str]:
    """One OpenCode permission rule."""
    return {"action": action, "resource": resource, "effect": effect}


def merge(managed: dict[str, Any], extra: dict[str, Any], path: str) -> dict[str, Any]:
    """Add client settings to a generated object; values the pack manages cannot be replaced."""
    result = dict(managed)
    for key, value in extra.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = merge(result[key], value, f"{path}.{key}")
        elif key in result:
            raise ValueError(f"{path}.{key} is managed by the pack")
        else:
            result[key] = value
    return result


def toml_table(data: dict[str, Any], prefix: str = "") -> list[str]:
    """Codex settings as TOML: keys first, then nested tables."""
    def key(name: str) -> str:
        return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else toml_value(name)
    def scalar(value: Any) -> bool:
        if isinstance(value, list):
            return all(scalar(item) for item in value)
        return isinstance(value, (str, bool, int, float))
    lines: list[str] = []
    tables: list[tuple[str, Any]] = []
    for name, value in data.items():
        if isinstance(value, dict):
            tables.append((name, value))
        elif scalar(value):
            lines.append(key(name) + " = " + toml_value(value))
        else:
            raise ValueError(f"clients.codex.{prefix}{name}: use strings, numbers, booleans, arrays of them or objects")
    for name, value in tables:
        # A table holding only subtables needs no header of its own.
        if not value or any(not isinstance(v, dict) for v in value.values()):
            lines += ["", f"[{prefix}{key(name)}]"]
        lines += toml_table(value, f"{prefix}{key(name)}.")
    return lines


def frontmatter_list(front: str, key: str) -> list[str] | None:
    """Items of a YAML list (block, flow or a single scalar) under key; None when absent."""
    lines = front.splitlines()
    for index, line in enumerate(lines):
        if not line.startswith(f"{key}:"):
            continue
        rest = line.split(":", 1)[1].split(" #", 1)[0].strip()
        if rest.startswith("[") and rest.endswith("]"):
            # Commas inside {a,b} belong to the glob.
            return [item.strip().strip('"').strip("'") for item in re.split(r",(?![^{]*\})", rest[1:-1]) if item.strip()]
        if rest:
            return [rest.strip('"').strip("'")]
        items = []
        for item in lines[index + 1:]:
            match = re.match(r"\s*- (.*)", item)
            if not match:
                break
            items.append(match.group(1).split(" #", 1)[0].strip().strip('"').strip("'"))
        return items
    return None


def load_rules(root: Path) -> list[tuple[str, str, list[str], str, str]]:
    """Every rule under .agents/rules as (relative name, kind, paths, description, body)."""
    rules: list[tuple[str, str, list[str], str, str]] = []
    for path in sorted((root / RULES).rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        match = re.match(r"^---\n(.*?)\n---\n(.*)$", path.read_text(), re.S)
        if not match:
            raise ValueError(f"Missing frontmatter: {rel}")
        front, body = match.groups()
        if frontmatter_list(front, "globs") is not None:
            raise ValueError(f"{rel}: globs is Cursor-only; use paths")
        paths = frontmatter_list(front, "paths") or []
        always = bool(re.search(r"^alwaysApply:\s*true\s*$", front, re.M))
        if always and paths:
            raise ValueError(f"{rel}: an alwaysApply rule cannot have paths; Claude Code would scope it")
        if always and re.search(r"^trigger:", front, re.M):
            raise ValueError(f"{rel}: an alwaysApply rule cannot have trigger; Antigravity already reads it in AGENTS.md")
        found = re.search(r"^description:[ \t]*(.*)$", front, re.M)
        description = found.group(1).strip().strip('"').strip("'") if found else ""
        def rebase(link: re.Match[str], rel: str = rel) -> str:
            target = link.group(1)
            if ":" in target or target.startswith(("/", "#")):
                return link.group(0)
            return "](" + posixpath.normpath(posixpath.dirname(rel) + "/" + target) + ")"
        body = re.sub(r"\]\(([^)]+)\)", rebase, body)
        kind = "always" if always else "scoped" if paths else "on-demand"
        rules.append((rel, kind, paths, description, body))
    return rules


AGENTS_IMPORT = re.compile(r"(?:^|\s)@(?:\./)?AGENTS\.md(?=\s|$)")


def claude_imports_agents(root: Path) -> bool:
    """True when CLAUDE.md imports AGENTS.md, so Claude Code already reads the generated block.

    Claude Code imports an @path anywhere in the text, also inside a sentence, but not in code blocks or spans."""
    path = root / "CLAUDE.md"
    if not path.is_file():
        return False
    fenced = False
    for line in path.read_text().splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced and AGENTS_IMPORT.search(re.sub(r"`[^`]*`", " ", line)):
            return True
    return False


def rule_links(root: Path) -> dict[str, str]:
    """Links under .claude/rules for the rules Claude Code loads natively; on-demand rules get none.

    Always-on rules are skipped when CLAUDE.md imports AGENTS.md, which already embeds them."""
    skip = {"on-demand"} | ({"always"} if claude_imports_agents(root) else set())
    links: dict[str, str] = {}
    for rel, kind, _, _, _ in load_rules(root):
        if kind not in skip:
            link = ".claude/rules/" + rel[len(RULES) + 1:]
            links[link] = posixpath.relpath(rel, posixpath.dirname(link))
    return links


def agent_models(name: str, models: Any) -> dict[str, dict[str, Any]]:
    """A subagent's `models`: {client: {"model", optional "effort"}} for the clients of AGENT_EFFORTS, each written only
    into that client's agent file, model first."""
    if not isinstance(models, dict):
        raise ValueError(f"{name}: models maps {', '.join(AGENT_EFFORTS)} to {{\"model\", \"effort\"}}")
    for client, entry in models.items():
        if client in UNSUPPORTED_MODELS:
            raise ValueError(f"{name}: models.{client} is not supported: {UNSUPPORTED_MODELS[client]}")
        if client not in AGENT_EFFORTS:
            raise ValueError(f"{name}: models.{client}: unknown client; models takes {', '.join(AGENT_EFFORTS)}")
        if not isinstance(entry, dict) or set(entry) - {"model", "effort"} or "model" not in entry:
            raise ValueError(f"{name}: models.{client} is {{\"model\": ID, \"effort\": LEVEL}}, effort optional")
        if not isinstance(entry["model"], str) or not MODEL_ID.fullmatch(entry["model"]):
            raise ValueError(f"{name}: models.{client}.model is one model id")
        if "effort" in entry and entry["effort"] not in AGENT_EFFORTS[client]:
            raise ValueError(f"{name}: models.{client}.effort is one of {', '.join(AGENT_EFFORTS[client])}")
    return {client: {key: entry[key] for key in ("model", "effort") if key in entry} for client, entry in models.items()}


DEFAULT_CONTEXT_WARN_PERCENT = 5


CONTEXT_KEYS = {"always_on_warn_percent", "window_tokens", "handoff_at_percent", "subagent_handoff_at_tokens", "transition"}


def context_warn_percent(config: dict[str, Any]) -> float:
    """The share of the context window (percent) above which doctor warns about the always-on context."""
    context = config.get("context", {})
    if unknown := set(context) - CONTEXT_KEYS:
        raise ValueError(f"unknown context key {', '.join(sorted(unknown))}; known: {', '.join(sorted(CONTEXT_KEYS))}")
    context_settings(config)
    value = context.get("always_on_warn_percent", DEFAULT_CONTEXT_WARN_PERCENT)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < 100:
        raise ValueError("context.always_on_warn_percent is a number above 0 and below 100")
    return value


NEW_SESSION_MODES = ("manual", "propose", "auto")
SKILL_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


def skills_exclude(config: dict[str, Any]) -> list[str]:
    """The pack skills the project leaves out (skills.exclude, project-owned), after checking the skills object."""
    skills = config.get("skills", {})
    if not isinstance(skills, dict) or set(skills) - {"exclude"}:
        raise ValueError("skills supports exclude only")
    names = skills.get("exclude", [])
    if not isinstance(names, list) or not all(isinstance(n, str) and SKILL_NAME.fullmatch(n) for n in names):
        raise ValueError("skills.exclude must be a list of skill names (lowercase letters, digits and hyphens)")
    return list(dict.fromkeys(names))


def excluded_skills(root: str | Path) -> list[str]:
    """skills.exclude of the project at root; none when its configuration is absent or unreadable (sync reports that)."""
    try:
        return skills_exclude(json.loads((Path(root) / "config/agent-pack.json").read_text()))
    except (OSError, ValueError, AttributeError):
        return []


def known_skills(base: str | Path) -> set[str]:
    """Skill names a pack or project at base has: skill folders and shared commands."""
    base = Path(base)
    return ({p.parent.name for p in (base / ".agents/skills").glob("*/SKILL.md")}
            | {p.stem for p in (base / "config/commands").glob("*.md")})


def unknown_excluded(root: Path, pack: Path) -> list[str]:
    """skills.exclude names that neither the project nor the pack has."""
    known = known_skills(root) | known_skills(pack)
    return [name for name in excluded_skills(root) if name not in known]


def in_excluded_skill(rel: str | Path, names: Iterable[str]) -> bool:
    """Whether the project path rel belongs to one of the excluded skills (its folder or its command source)."""
    parts = Path(rel).parts
    return len(parts) > 2 and any(
        (parts[:2] == (".agents", "skills") and parts[2] == name)
        or (parts[:2] == ("config", "commands") and parts[2] in (name, name + ".md")) for name in names)


# Commands the pack removed. config/agent-pack.json is the project's, so its invocation.auto_commands may still name one
# after the upgrade that deleted the command: sync passes over the name instead of failing on it.
REMOVED_COMMANDS = ("ap-preflight",)


def removed_auto_commands(root: Path, pack: Path) -> list[str]:
    """invocation.auto_commands names of the project at root that are commands the pack removed and no longer has."""
    try:
        auto = json.loads((Path(root) / "config/agent-pack.json").read_text()).get("invocation", {}).get("auto_commands", [])
        return sorted(name for name in REMOVED_COMMANDS
                      if name in auto and not (Path(pack) / "config/commands" / f"{name}.md").exists())
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def auto_commands(config: dict[str, Any], names: Iterable[str]) -> set[str]:
    """The shared commands an agent may start on its own (invocation.auto_commands; default none: every command is
    explicit-only), after checking the invocation object; names are the commands in config/commands. A name of
    REMOVED_COMMANDS that is no command here is left out, not refused."""
    names = set(names)
    invocation = config.get("invocation", {})
    if set(invocation) - {"auto_commands", "new_session"}:
        raise ValueError("invocation supports auto_commands and new_session only")
    auto = invocation.get("auto_commands", [])
    if not isinstance(auto, list) or not all(isinstance(name, str) for name in auto):
        raise ValueError("invocation.auto_commands must be a list of command names")
    unknown = sorted(set(auto) - names - set(REMOVED_COMMANDS))
    if unknown:
        raise ValueError("invocation.auto_commands names no command in config/commands: " + ", ".join(unknown))
    if invocation.get("new_session", "manual") not in NEW_SESSION_MODES:
        raise ValueError("invocation.new_session is one of " + ", ".join(NEW_SESSION_MODES))
    return set(auto) & names


def desired(root: Path, pack: Path | None = None, kept: Iterable[str] = ()) -> dict[str, str]:
    """Generated files for root. With pack (bootstrap's check before copying), a prompt_file under config/subagents/
    is read from pack when pack ships it, since the install or upgrade copies it there first, unless kept names it
    (an edited copy that an upgrade keeps)."""
    config = json.loads((root / "config/agent-pack.json").read_text())
    if not isinstance(config, dict):
        raise ValueError("Agent-pack configuration must be an object")
    if not all(isinstance(config.get(key, {}), dict) for key in ("mcpServers", "agents", "clients", "context",
                                                                 "invocation", "manager", "sessions", "skills")):
        raise ValueError("mcpServers, agents, clients, context, invocation, manager, sessions and skills must be objects")
    if set(config) - {"mcpServers", "agents", "clients", "context", "invocation", "manager", "sessions", "skills"}:
        raise ValueError("Unknown agent-pack configuration keys")
    guard_settings(config)
    manager_settings(config)
    context_warn_percent(config)
    clients = config.get("clients", {})
    if set(clients) - {"codex", "opencode"} or not all(isinstance(v, dict) for v in clients.values()):
        raise ValueError("clients supports codex and opencode objects only")
    if "mcp_servers" in clients.get("codex", {}):
        raise ValueError("clients.codex.mcp_servers is managed by the pack; use mcpServers")
    claude, opencode, antigravity, codex = mcp_configs(config.get("mcpServers", {}))
    native = "\n".join(toml_table(clients.get("codex", {})))
    files = {".mcp.json": json_text({"mcpServers": claude}),
             ".agents/mcp_config.json": json_text({"mcpServers": antigravity}),
             ".codex/config.toml": "# Generated by scripts/sync_agents.py; edit config/agent-pack.json.\n"
                                   + (native.strip("\n") + "\n\n" if native.strip() else "") + codex,
             ".codex/hooks.json": json_text(CODEX_HOOKS),
             ".agents/hooks.json": json_text(ANTIGRAVITY_HOOKS)}
    for name, agent in config.get("agents", {}).items():
        if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
            raise ValueError(f"Invalid agent name: {name}")
        if not isinstance(agent, dict):
            raise ValueError(f"{name}: agent entry must be an object")
        text = {k: v for k, v in agent.items() if k not in ("readonly", "models")}
        has_prompt, has_file = "prompt" in text, "prompt_file" in text
        if (has_prompt == has_file or set(text) - {"description", "prompt", "prompt_file"} or "description" not in text
                or not all(isinstance(v, str) and v.strip() for v in text.values())):
            raise ValueError(f"{name}: agent needs description and either prompt or prompt_file, plus optional readonly "
                             "and models")
        if not isinstance(agent.get("readonly", False), bool):
            raise ValueError(f"{name}: readonly must be true or false")
        models = agent_models(name, agent.get("models", {}))
        description = agent["description"]
        if has_file:
            prompt_path = check_parents(root, root / agent["prompt_file"])
            shipped = posixpath.normpath(agent["prompt_file"])
            if (pack is not None and shipped.startswith("config/subagents/") and shipped not in kept
                    and (pack / shipped).is_file()):
                prompt_path = check_parents(pack, pack / shipped)
            if not prompt_path.is_file():
                raise ValueError(f"{name}: prompt_file not found: {agent['prompt_file']}")
            prompt = prompt_path.read_text(encoding="utf-8").strip()
            if not prompt:
                raise ValueError(f"{name}: prompt_file is empty: {agent['prompt_file']}")
        else:
            prompt = agent["prompt"]
        # Codex agent files cannot set a sandbox: Codex ignores sandbox_mode there and subagents inherit the parent's
        # (developers.openai.com/codex/subagents, checked 2026-12-09), so it stays prompt-only.
        native = "permissionMode: plan\ndisallowedTools: Write, Edit, NotebookEdit\n" if agent.get("readonly") else ""
        chosen = "".join(f"{key}: {json.dumps(value)}\n" for key, value in models.get("claude", {}).items())
        md = ("---\nname: " + name + "\ndescription: " + json.dumps(description) + "\n" + chosen + native + "---\n\n"
              + prompt + "\n")
        files[f".claude/agents/{name}.md"] = md
        mode = "mode: subagent\n"
        if agent.get("readonly"):
            rules = [rule("edit", "*", "deny"), rule("shell", "*", "ask"),
                     *(rule("shell", command, "allow") for command in READONLY_SHELL),
                     *(rule("shell", command, "ask") for command in READONLY_SHELL_ASK)]
            mode += "permissions:\n" + "".join(
                f"  - action: {r['action']}\n    resource: {json.dumps(r['resource'])}\n    effect: {r['effect']}\n" for r in rules)
        files[f".opencode/agents/{name}.md"] = ("---\nname: " + name + "\ndescription: " + json.dumps(description)
                                                + "\n" + mode + "---\n\n" + prompt + "\n")
        tools = ANTIGRAVITY_READONLY if agent.get("readonly") else ANTIGRAVITY_TOOLS
        native = "inheritMcp: false\n" if agent.get("readonly") else ""
        files[f".agents/agents/{name}.md"] = ("---\nname: " + name + "\ndescription: " + json.dumps(description)
                                              + "\nmainAgent: false\nsubagent: true\n" + native
                                              + "tools: [" + ", ".join(tools) + "]\n---\n\n" + prompt + "\n")
        codex_keys = {"model": "model", "effort": "model_reasoning_effort"}
        files[f".codex/agents/{name}.toml"] = "\n".join(["name = " + toml_value(name),
            "description = " + toml_value(description),
            *(f"{codex_keys[key]} = {toml_value(value)}" for key, value in models.get("codex", {}).items()),
            "developer_instructions = " + toml_value(prompt), ""])
    commands = {}
    paths = sorted((root / "config/commands").glob("*.md"))
    auto = auto_commands(config, {path.stem for path in paths})
    left_out = set(skills_exclude(config))
    if required := sorted(auto & left_out):
        raise ValueError("skills.exclude names a command that invocation.auto_commands starts: " + ", ".join(required)
                         + "; remove it from one of them")
    paths = [path for path in paths if path.stem not in left_out]
    for path in paths:
        name = path.stem
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
            raise ValueError(f"Invalid command name: {path.name}")
        body = path.read_text()
        description = "Shared command: " + path.stem
        if body.startswith("---\n"):
            match = re.match(r"^---\n(.*?)\n---\n(.*)$", body, re.S)
            if not match:
                raise ValueError(f"Malformed command frontmatter: {path}")
            front, body = match.groups()
            for line in front.splitlines():
                if not line.startswith("description:"):
                    raise ValueError(f"{path}: portable command frontmatter supports only description")
                description = line.partition(":")[2].strip().strip('"').strip("'")
        # One skill for Claude, Codex and Antigravity, explicit-only unless invocation.auto_commands names it;
        # OpenCode gets a native command instead (and a skill deny rule below when explicit-only).
        manual = name not in auto
        files[f".agents/skills/{name}/SKILL.md"] = (
            "---\nname: " + name + "\ndescription: " + json.dumps(description) + "\n"
            + ("disable-model-invocation: true\n" if manual else "") + "---\n\n"
            + COMMAND_SKILL_LEAD + body.strip() + "\n")
        files[f".agents/skills/{name}/agents/openai.yaml"] = ("policy:\n  allow_implicit_invocation: "
                                                              + ("false" if manual else "true") + "\n")
        commands[name] = {"description": description, "template": body.strip()}
    oc: dict[str, Any] = {"$schema": "https://opencode.ai/config.json", "mcp": {"servers": opencode}}
    if commands:
        oc["commands"] = commands
    settings = dict(clients.get("opencode", {}))
    for name in ("$schema", "mcp", "commands"):
        if name in settings:
            raise ValueError(f"clients.opencode.{name} is managed by the pack")
    # OpenCode 2 still translates the 1.x names, which would bypass the checks above and the rule order below.
    for v1, name in (("command", "commands"), ("permission", "permissions")):
        if v1 in settings:
            raise ValueError(f"clients.opencode.{v1} is an OpenCode 1.x name; OpenCode 2 uses {name}")
    own = settings.pop("permissions", [])
    if not isinstance(own, list) or not all(isinstance(r, dict) and set(r) == {"action", "resource", "effect"}
                                            and all(isinstance(v, str) for v in r.values()) for r in own):
        raise ValueError("clients.opencode.permissions must be a list of {action, resource, effect} rules")
    # The last matching rule wins: OpenCode allows paths outside the project by default, so the pack asks first and the
    # project's rules may change that; its denied explicit-only command skills come last, so they cannot be allowed again.
    oc["permissions"] = [rule("external_directory", "*", "ask"), *own,
                         *(rule("skill", name, "deny") for name in commands if name not in auto)]
    files["opencode.json"] = json_text(merge(oc, settings, "clients.opencode"))
    sections = [START, "", "Generated from .agents/rules and the Paths of docs/agent-memory notes. Edit those, "
                           "then run python3 scripts/sync_agents.py.", ""]
    index: list[str] = []
    for rel, kind, rule_paths, description, body in load_rules(root):
        if kind == "always":
            sections += [f"### Shared rule: {rel[len(RULES) + 1:-3]}", "", body.strip(), ""]
        else:
            scope = "Paths: " + ", ".join(f"`{item}`" for item in rule_paths) if rule_paths else "On demand"
            index.append(f"- {rel}: {(description.rstrip('.') + '. ') if description else ''}{scope}.")
    if index:
        sections += ["### Scoped and on-demand rules", "",
                     "Before a task that matches a rule's paths or description, read that rule.", "", *index, ""]
    notes = [f"- {MEMORY}/{name} ({status}): {title}. Paths: " + ", ".join(f"`{glob}`" for glob in globs) + "."
             for name, title, status, globs in scoped_notes(root / MEMORY)]
    if notes:
        sections += ["### Memory notes for files", "",
                     "Before changing a file that matches a note's paths, read that note. Candidate notes are unverified.",
                     "", *notes, ""]
    sections += [END]
    agents = (root / "AGENTS.md").read_text()
    block = "\n".join(sections)
    if START in agents or END in agents:
        if agents.count(START) != 1 or agents.count(END) != 1 or agents.index(START) > agents.index(END):
            raise ValueError("Malformed generated rules block in AGENTS.md")
        agents = agents[:agents.index(START)] + block + agents[agents.index(END)+len(END):]
    else:
        agents = agents.rstrip() + "\n\n" + block + "\n"
    files["AGENTS.md"] = agents
    return files


@contextlib.contextmanager
def pack_lock(root: str | Path) -> Iterator[None]:
    lock = Path(tempfile.gettempdir()) / ("agent-pack-" + digest(str(Path(root).resolve())) + ".lock")
    with lock.open("a") as stream:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def prune_backups(root: str | Path, keep_last: int, older_than_days: int, apply: bool = False) -> list[str]:
    with pack_lock(root):
        return prune(Path(root).resolve(), keep_last, older_than_days, apply)


def legacy_layout(root: Path) -> list[str]:
    """Cursor-era paths that only pack 0.99 or older can migrate."""
    found = [rel for rel in (".cursor/skills", ".cursor/agent-pack-state.json")
             if (root / rel).exists() or (root / rel).is_symlink()]
    found += [rel for rel, old in ((".agents/skills", "../.cursor/skills"), (".claude/agents", "../.cursor/agents"),
                                   (".claude/commands", "../.cursor/commands"), (".opencode/commands", "../.cursor/commands"))
              if (root / rel).is_symlink() and str((root / rel).readlink()) == old]
    found += [".cursor/commands"] * any((root / ".cursor/commands").glob("*.md"))
    return found + [".cursor/rules"] * any((root / ".cursor/rules").rglob("*.mdc"))


def lock_state(root: str | Path) -> tuple[bool, bool] | None:
    """None without a lock, else (supported, workflow): supported when a pack 0.97.0 or newer wrote it, workflow when
    it may still record the removed task workflow (task_workflow true or absent; 0.99 needs --no-task-workflow then).
    An unreadable lock counts as an old one."""
    path = Path(root) / LOCK
    if not (path.is_file() or path.is_symlink()):
        return None
    try:
        lock = json.loads(path.read_text())
    except (OSError, ValueError):
        return False, True
    if not isinstance(lock, dict):
        return False, True
    workflow = lock.get("task_workflow", True) is not False
    match = re.match(r"(\d+)\.(\d+)\.(\d+)", lock["pack_version"]) if isinstance(lock.get("pack_version"), str) else None
    return bool(match) and tuple(map(int, cast(re.Match[str], match).groups())) >= SUPPORTED_LOCK and not workflow, workflow


def upgrade_first(root: str | Path, what: str) -> str:
    """The error for what only pack 0.99 migrates, with the 0.99 command that fits the project."""
    state = lock_state(root)
    command = ("--target <project> --preview" if state is None else
               "--target <project> --upgrade" + " --no-task-workflow" * state[1] + " --preview")
    return (f"{what}; this pack no longer migrates it: upgrade the project with agent-pack 0.99 first (its "
            f"scripts/bootstrap.py {command}, then without --preview), then with this pack")


def refuse_legacy_layout(root: Path) -> None:
    legacy = legacy_layout(root)
    if not legacy:
        return
    state = lock_state(root)
    if state and state[0] and set(legacy) <= {".cursor/rules", ".cursor/commands"}:
        # A current project: Cursor rules or commands added later, which pack 0.99 would not migrate either.
        raise ValueError("Cursor files the pack does not read: " + "; ".join(
            {".cursor/rules": ".cursor/rules/*.mdc (move each into .agents/rules as .md, paths instead of globs, or "
                              "remove it)",
             ".cursor/commands": ".cursor/commands/*.md (move each into config/commands or remove it)"}[rel]
            for rel in legacy))
    raise ValueError(upgrade_first(root, "Cursor-era layout (" + ", ".join(legacy) + ")"))


def sync_pack(root: str | Path, *, check: bool = False, migrate: bool = False, preview: bool = False,
              rollback: str | None = None, backups: Any = None, hook_event: dict[str, Any] | None = None) -> list[Any]:
    """Synchronize, check, preview or roll back. A changing run passes its backup ID to backups.append once the archive
    is saved, before its first write; bootstrap's append also records it in the upgrade journal."""
    root = Path(root).resolve()
    if rollback is None:
        refuse_legacy_layout(root)  # before the lock file in the temp directory; checked again under the lock
    with pack_lock(root):
        if rollback is not None:
            if check or migrate or preview:
                raise ValueError("Rollback cannot be combined with synchronization options")
            return restore_backup(root, rollback)
        return _sync_pack(root, check=check, migrate=migrate, preview=preview, backups=backups, hook_event=hook_event)


def _sync_pack(root: Path, *, check: bool, migrate: bool, preview: bool = False, backups: Any = None,
               hook_event: dict[str, Any] | None = None) -> list[Any]:
    refuse_legacy_layout(root)
    files = desired(root)
    links = rule_links(root)
    if not check:
        for name in antigravity_skipped(json.loads((root / "config/agent-pack.json").read_text()).get("mcpServers", {})):
            print(f"warning: MCP server {name} is left out of .agents/mcp_config.json: its headers refer to environment "
                  "variables, which Antigravity does not expand", file=sys.stderr)
    for rel, text in files.items():
        if rel.endswith('.toml'):
            try:
                tomllib.loads(text)
            except tomllib.TOMLDecodeError as error:
                raise ValueError(f'Invalid generated TOML in {rel}: {error}') from error
    state_path = root / STATE
    previous = json.loads(state_path.read_text()) if state_path.exists() else {}
    for rel in previous:
        if rel not in CONFIGS and not MANAGED.fullmatch(rel):
            raise ValueError(f"Invalid managed output path: {rel}")
    legacy_hook = root / ".codex/hooks.json"
    legacy = legacy_hook.is_file() and legacy_codex_hook(legacy_hook.read_text())
    for rel, text in files.items():  # a legacy Claude hook in .codex/hooks.json is reported below, not here
        path = root / rel
        if path.is_symlink() and not path.exists():  # sync never writes a symlink here: a dangling one is the project's
            raise ValueError(f"Unmanaged file would be overwritten: {rel}; preserve/migrate it first")
        current = path.read_text() if path.exists() else None
        if current != text and current is not None and rel != "AGENTS.md" and not (legacy and path == legacy_hook):
            if rel in previous and digest(current) != previous[rel]:
                raise ValueError(f"Edited generated file: {rel}; move changes to config/agent-pack.json")
            if rel not in previous:
                raise ValueError(f"Unmanaged file would be overwritten: {rel}; preserve/migrate it first")
    stale = set(previous) - set(files)
    # A generated skill the project now leaves out goes away unless it was edited: that copy stays, as the project's own.
    for name in excluded_skills(root):
        own = {rel for rel in stale if in_excluded_skill(rel, [name])}
        if any((root / rel).exists() and digest((root / rel).read_text()) != previous[rel] for rel in own):
            stale -= own
            if not check:
                print(f"warning: skill {name} is left out (skills.exclude) but its generated copy was edited; it is kept "
                      f"in .agents/skills/{name}, delete it by hand when it is no longer needed", file=sys.stderr)
    for rel in stale:
        path = root / rel
        if path.exists() and digest(path.read_text()) != previous[rel]:
            raise ValueError(f"Edited generated file would be deleted: {rel}")
    for rel, target in LINKS.items():
        path = root / rel
        if path.is_symlink() and str(path.readlink()) == target:
            continue
        if path.exists() or path.is_symlink():
            if not migrate and not check:
                raise ValueError(f"Expected link {rel} -> {target}; use --migrate to back up and replace existing content")
    # A link under .claude/rules that points into .agents/rules is generated; anything else there is the project's.
    generated = root / ".claude/rules"
    stale_links = []
    for path in sorted(generated.rglob("*")) if generated.is_dir() and not generated.is_symlink() else []:
        rel = path.relative_to(root).as_posix()
        ours = path.is_symlink() and Path(os.path.normpath(path.parent / path.readlink())).is_relative_to(root / RULES)
        if rel in links and not ours and (path.exists() or path.is_symlink()):
            raise ValueError(f"Unmanaged file would be overwritten: {rel}; keep rules only in {RULES}")
        if ours and rel not in links:
            stale_links.append(rel)
    manifest = {rel: digest(text) for rel, text in files.items() if rel != "AGENTS.md"}
    # Codex runs a command that an execpolicy rule allows (the default decision) outside its sandbox, for everyone who
    # opens the repository and in a run that reads a rule an agent committed earlier; such rules belong in ~/.codex.
    codex_rules = sorted(path.relative_to(root).as_posix() for path in (root / ".codex/rules").rglob("*.rules"))
    if codex_rules:
        raise ValueError(f"Codex execpolicy rules in the repository: {', '.join(codex_rules)}; a rule that allows a command "
                         "(the default) runs it outside Codex's sandbox for everyone who opens this repository, so "
                         "keep such rules in ~/.codex/rules and delete these files")
    if legacy and not check and not migrate:
        raise ValueError(
            "Legacy Claude hook in .codex/hooks.json (written by older packs, or by Codex importing Claude "
            "settings: turn that off with external-agent-import-sync-enabled = false in ~/.codex/config.toml); "
            "replace it with the pack's Codex hook with scripts/sync_agents.py --migrate or scripts/bootstrap.py")
    targets: dict[Path, Target] = {root / rel: text for rel, text in files.items()}
    targets.update({root / rel: None for rel in stale})
    targets[root / STATE] = json_text(manifest)
    targets.update({root / rel: ("symlink", target) for rel, target in {**LINKS, **links}.items()})
    targets.update({root / rel: None for rel in stale_links})
    planned = preview_changes(root, targets)
    if preview:
        return planned
    changes = [rel for _, rel, _, _ in planned]
    if check:
        return changes
    if not planned:
        return changes
    # Unchanged outputs need no write access; inspect only destinations in the plan.
    for _, rel, _, _ in planned:
        parent = (root / rel).parent
        while not parent.exists():
            parent = parent.parent
        if parent.is_file():
            parent = parent.parent
        if os.statvfs(parent).f_flag & os.ST_RDONLY:
            raise OSError(f"Read-only destination {rel}; run bootstrap outside the restricted agent sandbox")
    with guard_automatic_sync(root, hook_event) if hook_event is not None else contextlib.nullcontext():
        backup_id = apply_with_backup(root, targets, None if backups is None else backups.append)
        if backup_id:
            print(f'Sync backup: {BACKUPS}/{backup_id}', file=sys.stderr)
        for rel in [*stale, *stale_links]:
            # Do not leave an empty generated skill or rule directory behind.
            for parent in (root / rel).parents:
                if parent in (root / ".agents/skills", root / ".claude/rules", root) or not parent.is_dir() or any(parent.iterdir()):
                    break
                parent.rmdir()

    return changes


def preview_changes(root: Path, targets: dict[Path, Any]) -> list[tuple[str, str, Any, Any]]:
    """Return reviewable operations, including link/type and internal state changes."""
    changes: list[tuple[str, str, Any, Any]] = []
    for path, target in sorted(targets.items()):
        if path.is_symlink():
            before = ('symlink', str(path.readlink()))
        elif path.is_dir():
            before = ('directory', 'existing directory (preserved in migration backup)')
        elif path.exists():
            before = ('file', path.read_text())
        else:
            before = None
        after = target if isinstance(target, tuple) else (('file', target) if target is not None else None)
        if before != after:
            operation = 'create' if before is None else ('delete' if after is None else 'update')
            changes.append((operation, str(path.relative_to(root)), before, after))
    return changes


def print_preview(changes: list[tuple[str, str, Any, Any]]) -> None:
    if not changes:
        print('No changes.')
        return
    for operation in ('create', 'update', 'delete'):
        paths = [rel for action, rel, _, _ in changes if action == operation]
        if paths:
            print(f'{operation.upper()} ({len(paths)}):')
            for rel in paths:
                print(f'  {rel}')
    for _, rel, before, after in changes:
        def lines(value: tuple[str, str] | None) -> list[str]:
            if value is None:
                return []
            kind, text = value
            return (text if kind == 'file' else f'[{kind}] {text}\n').splitlines(keepends=True)
        old = '/dev/null' if before is None else 'a/' + rel
        new = '/dev/null' if after is None else 'b/' + rel
        for line in difflib.unified_diff(lines(before), lines(after), fromfile=old, tofile=new):
            sys.stdout.write(line)
            if not line.endswith('\n'):
                sys.stdout.write('\n\\ No newline at end of file\n')


def hook_output(client: str | None, error: str | None) -> dict[str, Any]:
    """Hooks never block the editor; Claude Code can still show the failure to the agent."""
    if error is None or client == "plain":
        return {}
    message = (f"Agent pack sync failed: {error}. AGENTS.md, .claude/rules and the client configurations stay "
               "out of date until this is resolved; python3 -B scripts/sync_agents.py --preview shows the plan.")
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": message}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--preview", action="store_true", help="show planned operations and diffs without changing project files")
    parser.add_argument("--hook", nargs="?", const="plain", choices=["plain", "claude"],
                        help="editor hook mode: never fail; claude also reports errors to the agent")
    parser.add_argument("--fail-on-change", action="store_true")
    parser.add_argument("--migrate", action="store_true")
    parser.add_argument("--rollback", metavar="ID", help="restore a sync backup if destinations have not been edited")
    parser.add_argument("--prune-backups", action="store_true",
                        help="list backups beyond --keep that are older than --older-than days; --yes deletes them")
    parser.add_argument("--keep", type=int, default=20, metavar="N")
    parser.add_argument("--older-than", type=int, default=30, metavar="DAYS")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    if args.prune_backups:
        if args.check or args.preview or args.hook or args.fail_on_change or args.migrate or args.rollback:
            parser.error("--prune-backups cannot be combined with synchronization options")
        try:
            for run_id in prune_backups(ROOT, args.keep, args.older_than, apply=args.yes):
                print(("deleted: " if args.yes else "would delete: ") + run_id)
        except (ValueError, OSError) as error:
            print(f"agent sync: {error}", file=sys.stderr)
            return 1
        return 0
    if args.yes:
        parser.error("--yes only applies to --prune-backups")
    if args.preview and (args.check or args.hook or args.fail_on_change):
        parser.error("--preview cannot be combined with --check, --hook or --fail-on-change")
    if args.rollback and (args.check or args.preview or args.hook or args.fail_on_change or args.migrate):
        parser.error("--rollback cannot be combined with synchronization options")
    hook_error = None
    try:
        hook_event = None
        if args.hook:
            raw = sys.stdin.read()
            event = json.loads(raw) if raw.strip() else {}
            hook_event = event if isinstance(event, dict) else {}
        changes = sync_pack(ROOT, check=args.check, migrate=args.migrate, preview=args.preview, rollback=args.rollback,
                            hook_event=hook_event)
        if args.preview:
            print_preview(changes)
            return 0
        if not args.hook:
            for path in changes:
                print(("restored: " if args.rollback else "out of sync: " if args.check else "synced: ") + path)
            if changes and args.check:
                print("run python3 scripts/sync_agents.py to update them", file=sys.stderr)
        found = skill_shell_findings(ROOT) if args.check and not args.hook else []
        # The pack's own skills run no load-time shell unless PACK_ALLOWED names the line; the project's own warn.
        shell = [finding for finding in found if finding.own and finding.key not in PACK_ALLOWED]
        for finding in shell:
            print(f"skill shell: {finding}")
        for finding in (finding for finding in found if not finding.own):
            print(f"skill shell (warning): {finding}")
        if shell:
            print("remove the load-time shell lines or name them in PACK_ALLOWED of scripts/skill_shell_guard.py",
                  file=sys.stderr)
        return int((bool(changes) or bool(shell)) and (args.check or args.fail_on_change))
    except (ValueError, OSError, TypeError) as error:
        print(f"agent sync: {error}", file=sys.stderr)
        hook_error = str(error)
        return 0 if args.hook else 1
    finally:
        if args.hook:
            print(json.dumps(hook_output(args.hook, hook_error)))


if __name__ == "__main__":
    raise SystemExit(main())
