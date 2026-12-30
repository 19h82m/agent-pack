#!/usr/bin/env python3
"""Console entry point for `uvx --from git+https://github.com/19h82m/agent-pack agent-pack <command>`."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if not (SCRIPTS.parent / 'config').is_dir() and (SCRIPTS / 'agent_pack_tree/scripts').is_dir():
    # Installed from a wheel (setup.py): run the scripts of the pack tree beside this module, whose ROOT has the
    # pack's config/, templates/ and .agents/, not the bare copies in site-packages.
    SCRIPTS = SCRIPTS / 'agent_pack_tree/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


COMMANDS = ('init', 'upgrade', 'accept-review', 'check-memory', 'doctor', 'projects', 'sync', 'preflight', 'worktrees', 'tidy', 'cooldown')


def bootstrap_parser(cmd: str) -> argparse.ArgumentParser:
    """Strict options for the commands that call bootstrap: a misspelt --preview must not run a real upgrade."""
    parser = argparse.ArgumentParser(prog=f'agent-pack {cmd}')
    if cmd == 'accept-review':
        parser.add_argument('paths', nargs='+', metavar='PATH', help='reviewed project-owned file to accept')
        parser.add_argument('--target', default='.', help='project root (default: the current folder)')
        return parser
    parser.add_argument('target', nargs='?', default='.', help='project root (default: the current folder)')
    parser.add_argument('--preview', action='store_true', help='list what would change; write nothing')
    if cmd == 'upgrade':
        parser.add_argument('--recover', action='store_true', help='restore safe files after an interrupted upgrade')
        parser.add_argument('--accept-review', action='append', default=[], metavar='PATH',
                            help='accept a reviewed project-owned file while upgrading')
    return parser


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ('-h', '--help'):
        print(f"Usage: agent-pack <{'|'.join(COMMANDS)}> [args...]; agent-pack <command> --help for its options")
        return 0
    cmd, rest = args[0], args[1:]
    if cmd in ('init', 'upgrade', 'accept-review'):
        import bootstrap
        opts = bootstrap_parser(cmd).parse_args(rest)  # an unknown option exits with code 2
        try:
            if cmd == 'init':
                return bootstrap.bootstrap(target=Path(opts.target), preview=opts.preview)
            if cmd == 'accept-review':
                return bootstrap.bootstrap(target=Path(opts.target), accept_review=opts.paths)
            return bootstrap.bootstrap(target=Path(opts.target), preview=opts.preview, upgrade=not opts.recover,
                                       accept_review=opts.accept_review, recover=opts.recover)
        except (ValueError, OSError) as error:  # as bootstrap.py reports them: one line, no traceback
            print(f'agent-pack: {error}', file=sys.stderr)
            return 1
    if cmd == 'check-memory':
        import check_memory
        # The project in the current folder, not the copy of the pack uvx runs from.
        root = Path.cwd()
        return check_memory.main(['--root', str(root), '--directory', str(root / 'docs/agent-memory'), *rest])
    if cmd == 'doctor':
        import doctor
        return doctor.main(rest)
    if cmd == 'projects':
        import projects
        return projects.main(rest)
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
    if cmd == 'tidy':
        import tidy
        return tidy.main(rest)
    if cmd == 'cooldown':
        import dependency_cooldown
        return dependency_cooldown.main(rest)
    print(f'agent-pack: unknown command {cmd!r}; one of: {", ".join(COMMANDS)}', file=sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
