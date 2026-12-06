"""Single source of truth for the four supported agent clients: metadata, executables, minimum versions and paths."""
from __future__ import annotations

CLIENTS = {
    'claude': {
        'label': 'Claude Code',
        'prefix': 'C',
        'executable': 'claude',
        'min_version': None,
        'generated_paths': ('.mcp.json', '.claude/agents/', '.claude/rules/', '.claude/skills'),
    },
    'codex': {
        'label': 'Codex',
        'prefix': 'X',
        'executable': 'codex',
        'min_version': None,
        'generated_paths': ('AGENTS.md', '.codex/config.toml', '.codex/agents/'),
    },
    'opencode': {
        'label': 'OpenCode',
        'prefix': 'O',
        'executable': 'opencode',
        'min_version': (2, 3, 2),
        'generated_paths': ('AGENTS.md', 'opencode.json', '.opencode/agents/'),
    },
    'antigravity': {
        'label': 'Antigravity',
        'prefix': 'G',
        'executable': 'agy',
        'min_version': (1, 5, 17),
        'generated_paths': ('AGENTS.md', '.agents/mcp_config.json', '.agents/agents/'),
    },
}

CLIENT_NAMES = tuple(CLIENTS)
