"""Shared constants of scripts/cross_check.py (the agents, their names and ID prefixes, the fallback triggers, the
steps, limits and prompts' fixed texts), RunError, the git() helper and the names of runs (slug, run_id). It imports
nothing of the other cross_check_* modules."""
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIG = 'config/cross-check.json'
# Which agent each step uses and its fallbacks; without it they come from CONFIG (derived_agents).
AGENTS_CONFIG = 'config/agents.json'
TEMPLATES = ROOT / 'templates/cross-check'
AGENTS = ('claude', 'codex', 'antigravity', 'opencode')
# The external agents: the agent of a step of one agent (against Claude Code), its fallbacks and review's chain.
SECONDS = AGENTS[1:]
# Claude Code's /code-review as an agent of a step that `review` runs, with a model and an effort of its own.
CODE_REVIEW = 'code-review'
REVIEWERS = (*SECONDS, CODE_REVIEW)
# The agents started in an empty folder outside the worktree, which they read by absolute paths.
APART = ('antigravity', 'opencode')
PREFIX = {'claude': 'C', 'codex': 'X', 'antigravity': 'A', 'opencode': 'O'}
NAMES = {'claude': 'Claude Code', 'codex': 'Codex', 'antigravity': 'Antigravity', 'opencode': 'OpenCode',
         CODE_REVIEW: "Claude Code's /code-review"}
# Why a side may pass to its next fallback: a usage limit, a client that cannot run here (not installed, not
# logged in, too old), a sign-in error, a model the account does not offer, a timeout. Without config/agents.json only
# the first two, as before it existed.
TRIGGERS = ('limit', 'not_ready', 'auth', 'model', 'timeout')
LEGACY_TRIGGERS = ('limit', 'not_ready')
# The agents whose review is marked `weak fallback` when config/agents.json has no `weak` (or there is no file):
# OpenCode's free models find few real defects and many wrong ones.
DEFAULT_WEAK = ('opencode:auto-free',)
# The trigger of each error of agent_runners.run.
TRIGGER_OF = {'limit': 'limit', 'missing_cli': 'not_ready', 'auth': 'auth', 'model': 'model', 'timeout': 'timeout'}
WHY = {'limit': 'hit its usage limit', 'not_ready': 'could not run here', 'auth': 'was not signed in',
       'model': 'refused its model', 'timeout': 'timed out'}
WHEN = {'limit': 'hits its usage limit', 'not_ready': 'cannot run', 'auth': 'is not signed in',
        'model': 'refuses its model', 'timeout': 'times out'}
# The steps of config/agents.json the pack's commands use. Projects may add their own; cross-check runs (start, check)
# take only external agents, review also ends in a subagent or a skill of the session.
DEFAULT_STEP = 'cross-check.second'
REVIEW_STEP = 'queue.task-review'
LOW_STEP = 'parallel.review-low'
STEPS = (DEFAULT_STEP, 'parallel.review', 'queue.held-review', REVIEW_STEP)
# The steps the pack's commands run `review` on.
REVIEW_STEPS = ('parallel.review', 'parallel.review-2', 'parallel.review-deep', LOW_STEP, 'parallel.review-fixup', REVIEW_STEP)
# The entry a review chain may end in, which the session runs itself: one of its subagents or its skills.
SESSION_RUN = re.compile(r'(subagent|skill):[a-z0-9][a-z0-9-]*')
STEP_NAME = re.compile(r'[a-z0-9][a-z0-9.-]*')
# The worktree of a review (review_name): its time, the pid and the start time of its process, the thread.
REVIEW_NAME = re.compile(r'review-\d{8}-\d{6}-(\d+)-(\d+)-\d+')
# review's exit code when the chain reached a subagent or a skill: the session runs it.
USE_SUBAGENT = 3
# How much of the file list Antigravity gets, which can neither search nor list.
FILES_LIMIT = 60_000
# The kinds of tokens Claude Code reports, by the key in its JSON usage; Codex's are counted alike in run_usage.
TOKEN_KINDS = {'input_tokens': 'input_tokens', 'cache_read_tokens': 'cache_read_input_tokens',
               'cache_write_tokens': 'cache_creation_input_tokens', 'output_tokens': 'output_tokens'}
# The usage counts a client reports as the totals of the whole session, not of one run, when a run continues a session:
# Claude Code's total_cost_usd (its usage is the run's own), Codex's turn.completed usage (its session file shows the
# run's own as last_token_usage) and agy's result usage (num_turns counts the earlier turns too). Seen with Claude Code
# 2.1.337, Codex 0.172 and agy 1.5.25; OpenCode's step_finish events are the run's own.
CUMULATIVE = {'claude': ('cost_usd',),
              'codex': ('tokens', 'input_tokens', 'cache_read_tokens', 'cache_write_tokens', 'output_tokens'),
              'antigravity': ('tokens', 'input_tokens', 'cache_read_tokens', 'output_tokens')}
# The only tools Claude Code is given (and no MCP servers: --strict-mcp-config without --mcp-config): it reads the
# worktree and answers.
CLAUDE_TOOLS = 'Read,Glob,Grep'
# How often one agent run may wait for its client's usage limit before the run fails, when the settings do not say
# (limit_waits).
LIMIT_WAITS = 5
# How long one agent run may wait for usage limits in all, when the settings do not say (max_limit_wait_seconds): a
# limit that resets later fails the run, to be resumed after the reset.
MAX_LIMIT_WAIT = 7200
# How long a run waits for another run of the same repository to finish adding or removing its worktree.
WORKTREE_LOCK_WAIT = 300
NO_FREE_MODEL = 'no free model available (opencode models lists none)'
STATUS_BLOCK = re.compile(r'```cross-check-status\s*\n(.*?)\n```', re.S)
TRANSLIT = {'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ж': 'zh', 'з': 'z', 'и': 'i', 'й': 'y',
            'к': 'k', 'л': 'l', 'м': 'm', 'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u',
            'ф': 'f', 'х': 'h', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh', 'щ': 'sht', 'ъ': 'a', 'ь': 'y', 'ю': 'yu', 'я': 'ya'}
INVALID = ('\n\nYour previous answer ended without a valid cross-check-status block: {why}. Answer again in full and end '
           'with exactly one such block.\n')


class RunError(Exception):
    # launch() sets it on a stopped run: each attempt that ran, as (result, usage), for the usage records.
    attempts: list[Any] | None = None


def git(repo: str | Path, *args: str, check: bool = True, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, env=env)
    if check and result.returncode:
        raise RunError(f"git {' '.join(args)}: {(result.stderr or result.stdout).strip()}")
    return result.stdout.strip()


# Names


def client_of(agent: str) -> str:
    """The client an agent runs in: its sign-in, efforts, usage and, as an author, its independence."""
    return 'claude' if agent == CODE_REVIEW else agent


def slug(text: str, limit: int = 40) -> str:
    """A Latin folder name from the first line of a task: Bulgarian transliterated by the official system (2009),
    lowercase, [a-z0-9-], at most limit characters."""
    line = next((s.strip().lstrip('#').strip() for s in text.splitlines() if s.strip()), '').lower()
    line = re.sub(r'ия\b', 'ia', line)
    line = ''.join(TRANSLIT.get(char, char) for char in line)
    name = re.sub(r'[^a-z0-9]+', '-', line).strip('-')
    return name[:limit].rstrip('-') or 'task'


def run_id(reports: Path, name: str, now: datetime | None = None) -> str:
    """A new run's name; its folder is made here, so two runs started in the same minute never share one."""
    stamp = (now or datetime.now()).strftime('%Y-%m-%d-%H%M')
    run, number = f'{stamp}-{name}', 1
    reports.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            (reports / run).mkdir()
            return run
        except FileExistsError:
            number += 1
            run = f'{stamp}-{name}-{number}'
