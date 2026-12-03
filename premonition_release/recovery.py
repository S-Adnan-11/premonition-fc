"""Private consistent SQLite backups and independently pinned input snapshots."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing

from .core import ReleaseError, canonical, checked_path, load_json, relative_name, sha256


def integrity(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ReleaseError("SQLite integrity verification failed")


def database_backup(database, output):
    """Use SQLite's online backup API; do not copy a live main file without its WAL."""
    source = checked_path(database)
    output = checked_path(output, fresh=True, outside_git=True)
    if not source.is_file() or source == output:
        raise ReleaseError("Missing backup source")
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".sqlite-backup-", dir=output.parent)
    os.close(fd)
    stage = Path(temp_name)
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(stage)) as dest:
            src.backup(dest)
            # A standalone backup must not depend on a transient destination WAL.
            dest.execute("PRAGMA journal_mode=DELETE")
        integrity(stage)
        if output.exists():
            raise ReleaseError("Backup output appeared during copy")
        os.rename(stage, output)
    finally:
        if stage.exists():
            stage.unlink()
    return {"schema_version": "premonition.sqlite-backup.v1", "backup_sha256": sha256(output.read_bytes()),
            "bytes": output.stat().st_size, "integrity": "ok", "method": "sqlite-online-backup"}


def database_restore(backup, output, backup_sha256):
    source = checked_path(backup)
    if not re.fullmatch(r"[0-9a-f]{64}", backup_sha256) or sha256(source.read_bytes()) != backup_sha256:
        raise ReleaseError("Backup differs from the independently retained pin")
    result = database_backup(source, output)
    result["schema_version"] = "premonition.sqlite-restore.v1"
    result["source_backup_sha256"] = backup_sha256
    result["native_event_validation"] = "required-through-native-export"
    return result


def snapshot(input_root, entries, output):
    """Copy only explicitly pinned private inputs; credentials are never backup members."""
    root = checked_path(input_root)
    output = checked_path(output, fresh=True, outside_git=True)
    if output.is_relative_to(root):
        raise ReleaseError("Snapshot must be separate from input root")
    if not isinstance(entries, dict) or not entries:
        raise ReleaseError("Snapshot needs explicit file paths and SHA-256 pins")
    members = {}
    for name, pin in entries.items():
        relative_name(name)
        if any(part.lower() in (".git", "config", ".env") or part.lower().startswith(".env.") for part in Path(name).parts):
            raise ReleaseError("Credential/configuration paths are excluded")
        path = checked_path(root/name)
        if not path.is_relative_to(root) or not path.is_file() or not re.fullmatch(r"[0-9a-f]{64}", str(pin)):
            raise ReleaseError("Invalid snapshot member")
        if path.suffix in (".sqlite", ".sqlite3") or path.name.endswith(("-wal", "-shm")):
            raise ReleaseError("Use native database backup separately")
        data = path.read_bytes()
        if sha256(data) != pin:
            raise ReleaseError("Snapshot member differs from retained pin")
        members[name] = data
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".inputs-stage-", dir=output.parent))
    try:
        for name, data in members.items():
            target = stage/"inputs"/name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        manifest = {"schema_version": "premonition.input-backup.v1", "files": dict(sorted(entries.items()))}
        (stage/"backup-manifest.json").write_bytes(canonical(manifest))
        if output.exists():
            raise ReleaseError("Snapshot output appeared during copy")
        os.rename(stage, output)
    except BaseException:
        if stage.exists():
            shutil.rmtree(stage)
        raise
    return {"files": len(entries), "manifest_sha256": sha256((output/"backup-manifest.json").read_bytes())}


def restore_inputs(backup, output, manifest_sha256):
    source = checked_path(backup)
    manifest_path = checked_path(source/"backup-manifest.json")
    checked_path(source/"inputs")
    if {p.name for p in source.iterdir()} != {"inputs", "backup-manifest.json"}:
        raise ReleaseError("Unexpected input backup member")
    if sha256(manifest_path.read_bytes()) != manifest_sha256:
        raise ReleaseError("Input backup differs from independently retained manifest pin")
    manifest = load_json(manifest_path)
    if set(manifest) != {"schema_version", "files"} or manifest["schema_version"] != "premonition.input-backup.v1":
        raise ReleaseError("Unsupported input backup")
    if {p.relative_to(source/"inputs").as_posix() for p in (source/"inputs").rglob("*") if p.is_file()} != set(manifest["files"]):
        raise ReleaseError("Input backup inventory differs")
    # Restore through the same pinned copy path; callers rebuild from <output>/inputs.
    return snapshot(source/"inputs", manifest["files"], output)
