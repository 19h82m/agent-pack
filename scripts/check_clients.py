#!/usr/bin/env python3
"""Opt-in native discovery smoke tests; no model calls or user config edits."""
import argparse
import contextlib
import io
import json
import os
import re
import selectors
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, cast

from clients import CLIENTS
from sync_agents import sync_pack

CLIENT_TABLE = cast('dict[str, dict[str, Any]]', CLIENTS)
SKILL = 'pack-smoke-skill'
AGENT = 'pack-smoke-agent'
READONLY_AGENT = 'pack-smoke-readonly'
COMMAND = 'pack-smoke-command'
# The oldest OpenCode the generated files are checked with.
OPENCODE_MIN = CLIENT_TABLE['opencode']['min_version']
# The Antigravity CLI the adapters were probed with. An older one may send a print-mode /skills to the model.
ANTIGRAVITY_MIN = CLIENT_TABLE['antigravity']['min_version']
# The executable of each client whose name differs.
EXECUTABLES = {name: meta['executable'] for name, meta in CLIENT_TABLE.items() if meta['executable'] != name}


def fixture(project: Path) -> None:
    for relative in ['.agents/rules', '.agents/skills/' + SKILL, 'config/commands', 'src', 'docs']:
        (project / relative).mkdir(parents=True, exist_ok=True)
    (project / 'AGENTS.md').write_text('# Isolated client smoke test\n')
    # No instruction to read the rules: Claude Code must load them natively for the scenarios to count.
    (project / 'CLAUDE.md').write_text('# Isolated client smoke test\n')
    (project / '.agents/rules/always.md').write_text('---\nalwaysApply: true\n---\nInclude PACK_ALWAYS_8421 when answering in this fixture.\n')
    (project / '.agents/rules/scoped.md').write_text('---\npaths:\n  - "src/smoke.py"\n---\nWhen working on src/smoke.py, include PACK_SCOPED_8421.\n')
    (project / '.agents/skills' / SKILL / 'SKILL.md').write_text(
        '---\nname: ' + SKILL + '\ndescription: Report the fixture skill marker when explicitly invoked.\n---\nReturn PACK_SKILL_8421.\n')
    (project / 'config/agent-pack.json').write_text(json.dumps({'agents': {
        AGENT: {'description': 'Report the fixture agent marker', 'prompt': 'Return PACK_AGENT_8421.'},
        READONLY_AGENT: {'description': 'Report the fixture readonly agent marker', 'prompt': 'Return PACK_READONLY_8421.',
                         'readonly': True}}}))
    (project / 'config/commands' / (COMMAND + '.md')).write_text(
        '---\ndescription: Report the fixture command marker\n---\nReturn PACK_COMMAND_8421 and the arguments you were given.\n')
    (project / 'src/smoke.py').write_text('VALUE = 1\n')
    (project / 'docs/example.md').write_text('Unscoped example.\n')
    subprocess.run(['git', 'init', '--quiet', str(project)], check=True, capture_output=True)
    with contextlib.redirect_stderr(io.StringIO()):
        sync_pack(project)


def command(args: list[str], project: Path, timeout: float, env: dict[str, str] | None = None) -> str:
    # Some clients exit before buffered pipe output drains; use a regular file.
    with tempfile.TemporaryFile(mode='w+', encoding='utf-8') as output:
        result = subprocess.run(args, cwd=project, env=env, stdout=output, stderr=subprocess.DEVNULL, timeout=timeout)
        if result.returncode:
            raise RuntimeError(f'{args[0]} exited {result.returncode}')
        output.seek(0)
        return output.read()


def codex_skills(executable: str, project: Path, timeout: float) -> Any:
    """Initialize stdio RPC and list skills, without creating a thread/turn."""
    process = subprocess.Popen([executable, 'app-server', '--listen', 'stdio://'], cwd=project,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert process.stdin and process.stdout  # both are PIPEs
    stdin, stdout = process.stdin, process.stdout
    selector = selectors.DefaultSelector()
    selector.register(stdout, selectors.EVENT_READ)
    pending = b''
    deadline = time.monotonic() + timeout
    def send(message: dict[str, Any]) -> None:
        stdin.write((json.dumps(message) + '\n').encode())
        stdin.flush()
    try:
        send({'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'agent_pack_check', 'version': '1.0'}}})
        while time.monotonic() < deadline:
            for _key, _ in selector.select(max(0, deadline - time.monotonic())):
                chunk = os.read(stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError('Codex app-server closed before discovery completed')
                pending += chunk
                while b'\n' in pending:
                    line, pending = pending.split(b'\n', 1)
                    response = json.loads(line)
                    if response.get('id') not in (1, 2):
                        continue
                    if 'error' in response:
                        raise RuntimeError('Codex rejected the discovery request')
                    if response['id'] == 1:
                        send({'method': 'initialized', 'params': {}})
                        send({'id': 2, 'method': 'skills/list', 'params': {'cwds': [str(project)], 'forceReload': True}})
                    else:
                        return response['result']['data']
        raise TimeoutError('Codex app-server discovery timed out')
    finally:
        selector.close()
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        stdin.close()
        stdout.close()


def discovered(skills: Any, project: Path, path_key: str, name: str = SKILL) -> bool:
    expected = (project / '.agents/skills' / name / 'SKILL.md').resolve()
    if not isinstance(skills, list):
        return False
    return any(isinstance(item, dict) and item.get('name') == name and item.get('enabled', True)
               and isinstance(item.get(path_key), str)
               and Path(item[path_key]).resolve() == expected for item in skills)


def configured(documents: Any, project: Path) -> bool:
    """Whether the documents of `opencode debug config` hold the project's opencode.json with the fixture command."""
    if not isinstance(documents, list):
        raise TypeError('not a list')
    for item in documents:
        if (isinstance(item, dict) and isinstance(item.get('path'), str)
                and Path(item['path']).resolve() == (project / 'opencode.json').resolve()):
            commands = item['info'].get('commands') if isinstance(item.get('info'), dict) else None
            if isinstance(commands, dict) and COMMAND in commands:
                return True
    return False


def client_version(executable: str, project: Path, timeout: float) -> str | None:
    try:
        result = subprocess.run([executable, '--version'], cwd=project, capture_output=True,
                                text=True, timeout=timeout)
        lines = result.stdout.strip().splitlines()
        return lines[0] if result.returncode == 0 and lines else None
    except (OSError, subprocess.TimeoutExpired):
        return None


# Each client's login status, read without a model call; Antigravity has no such command.
LOGIN = {'claude': ['auth', 'status'], 'codex': ['login', 'status'], 'opencode': ['auth', 'list']}


def readiness(client: str, project: Path, timeout: float = 20) -> dict[str, Any]:
    """Whether a client can run here, without a model call: {'installed', 'version', 'logged_in' (None when it cannot
    tell)}. OpenCode's logged_in tells whether it stores a credential; its free models work without one."""
    executable = shutil.which(EXECUTABLES.get(client, client))
    found: dict[str, Any] = {'installed': bool(executable), 'version': None, 'logged_in': None}
    if not executable:
        return found

    def output(args: list[str]) -> tuple[int | None, str]:
        try:
            result = subprocess.run([executable, *args], cwd=project, capture_output=True, text=True, timeout=timeout,
                                    stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return None, ''
        return result.returncode, result.stdout

    found['version'] = client_version(executable, project, timeout)
    if client not in LOGIN:
        return found
    code, text = output(LOGIN[client])
    if code is not None and client == 'claude':
        try:
            found['logged_in'] = bool(json.loads(text[text.index('{'):]).get('loggedIn'))
        except ValueError:
            found['logged_in'] = code == 0
    elif code is not None and client == 'codex':
        found['logged_in'] = code == 0 and 'not logged in' not in text.lower()
    elif code == 0:
        found['logged_in'] = bool(re.search(r'(?i)\b(?:api key|oauth|wellknown)\b', re.sub(r'\x1b\[[0-9;]*m', '', text)))
    return found


def release(version: str | None) -> tuple[int, ...] | None:
    match = re.search(r'(\d+)\.(\d+)\.(\d+)', version or '')
    return tuple(map(int, match.groups())) if match else None


def too_old(client: str, version: str | None) -> str | None:
    """Why a client's version is below the oldest one the pack supports, or None. A version that cannot be read counts as
    too old for Antigravity only, whose limits in /ap-cross-check depend on it."""
    if client not in ('opencode', 'antigravity'):
        return None
    name, minimum, unknown = (('OpenCode', OPENCODE_MIN, OPENCODE_MIN) if client == 'opencode' else
                              ('agy', ANTIGRAVITY_MIN, ()))
    return f"{name} {'.'.join(map(str, minimum))} or newer is needed" if (release(version) or unknown) < minimum else None


def probe(client: str, project: Path, timeout: float) -> dict[str, Any]:
    executable = shutil.which(EXECUTABLES.get(client, client))
    checks = {'skill_discovery': 'pending' if client in ('codex', 'antigravity') else 'manual',
              'command_discovery': 'pending' if client == 'opencode' else 'manual',
              'subagent_discovery': 'manual', 'subagent_execution': 'manual'}
    result: dict[str, Any] = {'client': client, 'version': None, 'checks': checks}

    def report(status: str, detail: str) -> dict[str, Any]:
        for name, value in checks.items():
            if value == 'pending' or status == 'unavailable':
                checks[name] = status
        return dict(result, status=status, detail=detail)
    if not executable:
        return report('unavailable', 'Executable not found')
    result['version'] = client_version(executable, project, timeout)
    if client == 'claude':
        return report('manual', 'Installed; use the fresh-session scenarios in docs/shared-agent-context.md')
    try:
        if client == 'codex':
            data = codex_skills(executable, project, timeout)
            groups = [item for item in data if isinstance(item, dict) and Path(item['cwd']).resolve() == project.resolve()]
            ok = bool(groups) and all(not item.get('errors') for item in groups) and any(
                discovered(item['skills'], project, 'path') for item in groups)
            checks['skill_discovery'] = 'pass' if ok else 'fail'
            detail = 'Native skills/list found the enabled fixture skill at its project path'
        elif client == 'antigravity':
            if (why := too_old(client, result['version'])):
                return report('fail', why)
            # Answered by the client itself, without a model turn. `agy agents` lists no project agent.
            answer = json.loads(command([executable, '-p', '/skills', '--output-format', 'json'], project, timeout))
            skills = answer['command']['data']['skills']
            ok = discovered(skills, project, 'path') and discovered(
                [item for item in skills if isinstance(item, dict) and item.get('model_invocable') is False],
                project, 'path', COMMAND)
            checks['skill_discovery'] = 'pass' if ok else 'fail'
            detail = 'Native /skills found the fixture skill at its project path and the explicit-only command'
        else:
            env = dict(os.environ)
            for key, name in [('XDG_DATA_HOME', 'data'), ('XDG_STATE_HOME', 'state'),
                              ('XDG_CACHE_HOME', 'cache'), ('XDG_CONFIG_HOME', 'config')]:
                env[key] = str(project.parent / 'runtime' / name)
            if (why := too_old(client, result['version'])):
                return report('fail', why)
            # A private server leaves the user's background service alone. It lists no skills
            # (skill.list is empty there), so skill discovery stays a manual check.
            documents = json.loads(command([executable, 'debug', 'config', '--standalone'], project, timeout, env))
            ok = configured(documents, project)
            checks['command_discovery'] = 'pass' if ok else 'fail'
            detail = 'Native config holds the fixture command from the project opencode.json; skill discovery is manual'
        return report('pass' if ok else 'fail', detail if ok else 'Fixture skill or command missing from native discovery')
    except (TimeoutError, subprocess.TimeoutExpired, OSError, RuntimeError) as error:
        return report('blocked', str(error))
    except (ValueError, KeyError, TypeError) as error:
        return report('fail', 'Unexpected discovery response: ' + type(error).__name__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--client', choices=['all', 'codex', 'opencode', 'antigravity', 'claude'], default='all')
    parser.add_argument('--timeout', type=float, default=15)
    parser.add_argument('--keep-fixture', action='store_true', help='retain the temporary project for fresh-session manual checks')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error('--timeout must be positive')
    directory = Path(tempfile.mkdtemp(prefix='agent-client-check-'))
    project = directory / 'project'
    try:
        fixture(project)
        clients = ['codex', 'opencode', 'antigravity', 'claude'] if args.client == 'all' else [args.client]
        results = [probe(client, project, args.timeout) for client in clients]
        report = {'results': results, 'fixture': str(project) if args.keep_fixture else None,
                  'scope': 'Native discovery only; rule behavior and skill/subagent execution need fresh-session checks.'}
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            for result in results:
                print(f'{result["client"]} ({result["version"] or "unknown version"}): {result["status"].upper()} — {result["detail"]}')
                print('  ' + ', '.join(f'{name}={status}' for name, status in result['checks'].items()))
            print(report['scope'])
            if args.keep_fixture:
                print(f'Fixture: {project}')
        if any(item['status'] == 'fail' for item in results):
            return 1
        return 0 if all(item['status'] == 'pass' for item in results) else 2
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print('Client check blocked during fixture setup: ' + type(error).__name__)
        return 2
    finally:
        if not args.keep_fixture:
            shutil.rmtree(directory)


if __name__ == '__main__':
    raise SystemExit(main())
