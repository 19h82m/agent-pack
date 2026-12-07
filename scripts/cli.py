#!/usr/bin/env python3
"""Console entry point for `uvx --from git+https://github.com/19h82m/agent-pack agent-pack <command>`."""
from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ('-h', '--help'):
        print('Usage: agent-pack <init|upgrade|doctor|sync|preflight|worktrees> [args...]')
        return 0
    cmd, rest = args[0], args[1:]
    if cmd in ('init', 'upgrade'):
        import bootstrap
        target = rest[0] if rest and not rest[0].startswith('-') else '.'
        flags = rest[1:] if rest and not rest[0].startswith('-') else rest
        try:
            if cmd == 'init':
                return bootstrap.bootstrap(target=Path(target), preview='--preview' in flags)
            return bootstrap.bootstrap(target=Path(target), preview='--preview' in flags, upgrade=True,
                                       recover='--recover' in flags)
        except (ValueError, OSError) as error:  # as bootstrap.py reports them: one line, no traceback
            print(f'agent-pack: {error}', file=sys.stderr)
            return 1
    if cmd == 'doctor':
        import doctor
        return doctor.main(rest)
    if cmd == 'sync':
        import sync_agents
        sys.argv = ['sync_agents.py', *rest]
        return sync_agents.main()
    if cmd == 'preflight':
        import preflight
        return preflight.main(rest)
    if cmd == 'worktrees':
        import worktrees
        return worktrees.main(rest)
    print(f'agent-pack: unknown command {cmd!r}', file=sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
