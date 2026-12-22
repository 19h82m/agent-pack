"""Per-run local backups and guarded rollback for the agent-pack synchronizer."""
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKUPS = '.agents/sync-backups'
# A file's content, a symlink as ('symlink', target), or None for a path that must not exist.
Target = str | tuple[str, str] | None
FIXED = {'AGENTS.md', '.mcp.json', 'opencode.json', '.codex/config.toml', '.codex/hooks.json', '.agents/mcp_config.json',
         '.agents/hooks.json', '.agents/agent-pack-state.json', '.claude/skills', '.claude/commands', '.opencode/commands'}


def safe_path(root: Path, relative: str) -> Path:
    """Allow pack-owned paths only; never traverse a symlink parent."""
    path = Path(relative)
    if path.is_absolute() or '..' in path.parts or str(path) != relative:
        raise ValueError(f'Invalid backup path: {relative}')
    if relative not in FIXED and not re.fullmatch(
        r'(?:\.claude/rules/(?:[^/]+/)*[^/]+\.md|'
        r'\.claude/agents/[a-z][a-z0-9-]*\.md|\.opencode/agents/[a-z][a-z0-9-]*\.md|'
        r'\.codex/agents/[a-z][a-z0-9-]*\.toml|\.agents/agents/[a-z][a-z0-9-]*\.md|\.agents/skills/[a-z0-9-]+/(?:SKILL\.md|agents/openai\.yaml))', relative
    ):
        raise ValueError(f'Unmanaged backup path: {relative}')
    return check_parents(root, root / path)


def check_parents(root: Path, destination: Path) -> Path:
    """Refuse a destination reached through a symlinked directory below root."""
    for parent in destination.parents:
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError(f'Symlink parent is not supported: {parent}')
    return destination


def fingerprint(path: Path) -> dict[str, Any] | None:
    if path.is_symlink():
        return {'kind': 'symlink', 'target': str(path.readlink())}
    if not path.exists():
        return None
    mode = stat.S_IMODE(path.stat().st_mode)
    if path.is_file():
        return {'kind': 'file', 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'mode': mode}
    if path.is_dir():
        return {'kind': 'directory', 'mode': mode,
                'children': {p.name: fingerprint(p) for p in sorted(path.iterdir())}}
    raise ValueError(f'Unsupported file type: {path}')


def target_fingerprint(target: Target) -> dict[str, Any] | None:
    if target is None:
        return None
    if isinstance(target, tuple):
        return {'kind': 'symlink', 'target': target[1]}
    return {'kind': 'file', 'sha256': hashlib.sha256(target.encode('utf-8')).hexdigest(), 'mode': 0o644}


def private_dirs(path: str | Path) -> Path:
    """Create the folder and its missing parents private (0700) whatever the umask; an existing folder keeps its mode."""
    path = Path(path)
    for folder in [*reversed(path.parents), path]:
        if folder.is_dir():
            continue
        try:
            folder.mkdir(0o700)
        except FileExistsError:
            continue
        folder.chmod(0o700)
    return path


def atomic_bytes(path: Path, data: bytes, mode: int | None = None) -> None:
    """Replace path atomically; mode None means a new file as the user's umask allows (0666 minus umask)."""
    if mode is None:
        mask = os.umask(0)
        os.umask(mask)
        mode = 0o666 & ~mask
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        os.chmod(name, mode)
        os.replace(name, path)
    finally:
        if os.path.lexists(name):
            os.unlink(name)


def save_manifest(folder: Path, manifest: dict[str, Any]) -> None:
    atomic_bytes(folder / 'manifest.json', (json.dumps(manifest, indent=2) + '\n').encode(), 0o600)


def remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def copy_node(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        destination.symlink_to(source.readlink())
    elif source.is_dir():
        shutil.copytree(source, destination, symlinks=True)
    else:
        shutil.copy2(source, destination)


def install_target(path: Path, target: Target) -> None:
    if target is None:
        remove(path)
    elif isinstance(target, tuple):
        remove(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target[1])
    else:
        atomic_bytes(path, target.encode('utf-8'), 0o644)


def backup_base(root: Path) -> Path:
    base = root / BACKUPS
    if (root / '.agents').is_symlink() or base.is_symlink():
        raise ValueError('Backup directory must not be a symlink')
    return base


def apply_with_backup(root: Path, targets: dict[Path, Target],
                      started: Callable[[str], object] | None = None) -> str | None:
    """Back up every changed destination before the first project mutation; started(run_id), when given, runs once
    the archive is saved and before the first write, so a caller can record the ID where a killed run is found."""
    entries: list[dict[str, Any]] = []
    work: list[tuple[Path, Target]] = []
    for path, target in sorted(targets.items()):
        relative = str(path.relative_to(root))
        safe_path(root, relative)
        before, after = fingerprint(path), target_fingerprint(target)
        if before and before['kind'] == 'file' and isinstance(target, str) and path.read_text() == target:
            continue
        if before != after:
            entries.append({'path': relative, 'before': before, 'after': after})
            work.append((path, target))
    if not entries:
        return None
    base = backup_base(root)
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(base, 0o700)
    # Archives hold old local configuration; keep them out of Git whatever the project's .gitignore says.
    ignore = base / '.gitignore'
    if not ignore.is_symlink() and not ignore.exists():
        atomic_bytes(ignore, b'*\n', 0o600)
    run_id = datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ-') + uuid.uuid4().hex[:12]
    folder = base / run_id
    folder.mkdir(mode=0o700)
    manifest = {'version': 1, 'root': str(root.resolve()), 'id': run_id,
                'status': 'pending', 'entries': entries}
    for index, entry in enumerate(entries):
        if entry['before'] is not None:
            archive = folder / 'before' / str(index)
            copy_node(root / entry['path'], archive)
            if fingerprint(archive) != entry['before']:
                raise ValueError(f'File changed during backup: {entry["path"]}')
    save_manifest(folder, manifest)
    # Catch editor changes made while the archive was being created.
    for entry in entries:
        if fingerprint(safe_path(root, entry['path'])) != entry['before']:
            raise ValueError(f'File changed during backup: {entry["path"]}; backup {run_id}')
    if started is not None:
        started(run_id)
    try:
        for entry, (path, target) in zip(entries, work, strict=True):
            if fingerprint(safe_path(root, entry['path'])) != entry['before']:
                raise ValueError(f'File changed during synchronization: {entry["path"]}')
            install_target(path, target)
            if fingerprint(path) != entry['after']:
                raise ValueError(f'Unexpected result: {entry["path"]}')
        manifest['status'] = 'complete'
        save_manifest(folder, manifest)
    except (OSError, ValueError) as error:
        raise ValueError(f'Synchronization incomplete; backup {run_id}: {error}') from error
    return run_id


def prune(root: Path, keep_last: int, older_than_days: int, apply: bool = False) -> list[str]:
    """Return (and with apply, delete) runs beyond keep_last that are older than older_than_days."""
    if keep_last < 0 or older_than_days < 0:
        raise ValueError('--keep and --older-than must not be negative')
    base = backup_base(root)
    if not base.is_dir():
        return []
    runs = sorted((p for p in base.iterdir() if re.fullmatch(r'\d{8}T\d{6}Z-[0-9a-f]{12}', p.name)),
                  key=lambda p: p.name, reverse=True)
    cutoff = datetime.now(UTC).timestamp() - older_than_days * 86400
    selected = []
    for folder in runs[keep_last:]:
        created = datetime.strptime(folder.name[:16], '%Y%m%dT%H%M%SZ').replace(tzinfo=UTC)
        if created.timestamp() >= cutoff or folder.is_symlink() or (folder / 'manifest.json').is_symlink():
            continue
        try:
            status = json.loads((folder / 'manifest.json').read_text()).get('status')
        except (OSError, ValueError, AttributeError):
            continue
        # Interrupted syncs and rollbacks stay so --rollback can retry them.
        if status in {'complete', 'rolled-back'}:
            selected.append(folder.name)
            if apply:
                shutil.rmtree(folder)
    return selected


def rollback(root: Path, run_id: str) -> list[str]:
    """Validate the entire archive and all destinations before restoring any."""
    if not re.fullmatch(r'\d{8}T\d{6}Z-[0-9a-f]{12}', run_id):
        raise ValueError('Invalid backup ID')
    folder = backup_base(root) / run_id
    if folder.is_symlink() or (folder / 'manifest.json').is_symlink():
        raise ValueError('Backup metadata must not be a symlink')
    manifest = json.loads((folder / 'manifest.json').read_text())
    if (not isinstance(manifest, dict) or manifest.get('version') != 1
            or manifest.get('root') != str(root.resolve()) or manifest.get('id') != run_id
            or manifest.get('status') not in {'pending', 'complete', 'rolling-back', 'rolled-back'}
            or not isinstance(manifest.get('entries'), list) or not manifest['entries']):
        raise ValueError('Invalid backup manifest or different repository')
    paths = set()
    restore = []
    for index, entry in enumerate(manifest['entries']):
        if not isinstance(entry, dict) or set(entry) != {'path', 'before', 'after'} or not isinstance(entry['path'], str):
            raise ValueError('Invalid backup entry')
        relative = entry['path']
        path = safe_path(root, relative)
        if relative in paths:
            raise ValueError(f'Duplicate backup path: {relative}')
        paths.add(relative)
        archive = folder / 'before' / str(index)
        if (folder / 'before').is_symlink():
            raise ValueError('Backup payload parent must not be a symlink')
        if fingerprint(archive) != entry['before']:
            raise ValueError(f'Backup payload damaged: {relative}')
        current = fingerprint(path)
        if current != entry['before'] and current != entry['after']:
            raise ValueError(f'Rollback blocked by subsequent edits: {relative}')
        if current != entry['before']:
            restore.append((path, archive, entry))
    if manifest['status'] == 'rolled-back':
        if restore:
            raise ValueError('Backup was already rolled back; do not reuse it for a later sync')
        return []
    manifest['status'] = 'rolling-back'
    save_manifest(folder, manifest)
    for path, archive, entry in restore:
        if fingerprint(safe_path(root, entry['path'])) != entry['after']:
            raise ValueError(f'Rollback blocked by subsequent edits: {entry["path"]}')
        before = entry['before']
        if before is None:
            remove(path)
        elif before['kind'] == 'file':
            atomic_bytes(path, archive.read_bytes(), before['mode'])
        else:
            remove(path)
            copy_node(archive, path)
    manifest['status'] = 'rolled-back'
    save_manifest(folder, manifest)
    return [entry['path'] for _, _, entry in restore]
