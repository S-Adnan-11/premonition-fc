"""Verify, package, preview, select and recover local Premonition releases."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3

from .core import ReleaseError, load_json, package, promote, verify, verify_package
from .preview import preview_server
from .recovery import database_backup, database_restore, restore_inputs, snapshot


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("verify", help="Verify builder output or a release package")
    check.add_argument("--site", type=Path, required=True)
    make = commands.add_parser("package", help="Create a fresh deterministic local package")
    make.add_argument("--site", type=Path, required=True)
    make.add_argument("--output", type=Path, required=True)
    make.add_argument("--source-sha", required=True)
    make.add_argument("--allowlist", type=Path, required=True, help="JSON array of exact public paths returned by the builder")
    preview = commands.add_parser("preview", help="Serve only a verified package on loopback")
    preview.add_argument("--site", type=Path, required=True)
    preview.add_argument("--port", type=int, default=8765)
    select = commands.add_parser("promote", help="Atomically select a local release version")
    select.add_argument("--package", type=Path, required=True)
    select.add_argument("--releases", type=Path, required=True)
    select.add_argument("--name", required=True)
    backup = commands.add_parser("backup", help="Consistent private SQLite backup")
    backup.add_argument("--database", type=Path, required=True)
    backup.add_argument("--output", type=Path, required=True)
    restore = commands.add_parser("restore", help="Restore SQLite to a fresh private destination")
    restore.add_argument("--backup", type=Path, required=True)
    restore.add_argument("--backup-sha256", required=True)
    restore.add_argument("--output", type=Path, required=True)
    inputs = commands.add_parser("snapshot", help="Back up explicitly pinned private build inputs")
    inputs.add_argument("--input-root", type=Path, required=True)
    inputs.add_argument("--index", type=Path, required=True, help="JSON mapping relative names to independent SHA-256 pins")
    inputs.add_argument("--output", type=Path, required=True)
    recover = commands.add_parser("restore-inputs", help="Restore pinned build inputs into a fresh private directory")
    recover.add_argument("--backup", type=Path, required=True)
    recover.add_argument("--manifest-sha256", required=True)
    recover.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "verify":
            result = verify_package(args.site) if (args.site/"release-manifest.json").exists() else verify(args.site)
        elif args.command == "package":
            result = package(args.site, args.output, args.source_sha,
                             expected_files=load_json(args.allowlist) if args.allowlist else None)
        elif args.command == "promote":
            result = promote(args.package, args.releases, args.name)
        elif args.command == "backup":
            result = database_backup(args.database, args.output)
        elif args.command == "restore":
            result = database_restore(args.backup, args.output, args.backup_sha256)
        elif args.command == "snapshot":
            result = snapshot(args.input_root, load_json(args.index), args.output)
        elif args.command == "restore-inputs":
            result = restore_inputs(args.backup, args.output, args.manifest_sha256)
        else:
            with preview_server(args.site, args.port) as server:
                print(f"Premonition local preview: http://127.0.0.1:{server.server_port}/", flush=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
            return 0
    except (ReleaseError, OSError, TypeError, KeyError, sqlite3.Error) as exc:
        # Do not echo arbitrary input values or source paths into routine receipts.
        print(json.dumps({"status": "failed", "command": args.command, "reason": str(exc) if isinstance(exc, ReleaseError) else type(exc).__name__}))
        return 2
    print(json.dumps({"status": "pass", "command": args.command, "result": result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
