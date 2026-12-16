"""Online backup of the SQLite database (Phase 6, "Prepare enterprise deployment workflows").

SQLite holds the API keys, the audit log, documents, conversations, runs,
approvals and the usage ledger. This command copies it while the server is
running, with SQLite's online backup API (a consistent snapshot, also in
WAL mode), then checks the copy with ``PRAGMA integrity_check``::

    python -m app.core.backup /backups/koreai-2026-12-16.db [--db /data/koreai.db]

``--db`` defaults to ``SQLITE_PATH``. The destination must not exist (a
backup never overwrites another). The copy is written and checked in a hidden
file next to the destination, then published under its name in one step, so
a failed or interrupted backup leaves no file there. To restore: stop the backend, replace the
file at ``SQLITE_PATH`` with the backup (removing any ``-wal`` and ``-shm``
files next to it), and start the backend again.

The backup holds API key hashes, audit records and document text: store it
as carefully as the database itself.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO


class BackupError(Exception):
    pass


def backup(source: str | Path, destination: str | Path) -> int:
    """Copy the database at ``source`` to ``destination``; returns its size in bytes."""
    source, destination = Path(source), Path(destination)
    if not source.is_file():
        raise BackupError(f"no database at {source}")
    if destination.exists():
        raise BackupError(f"{destination} already exists; choose a new file")
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    os.close(fd)
    partial = Path(name)
    try:
        # A file: URI with the path percent-encoded, so "#" or "?" in it stay
        # part of the file name.
        src = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(partial)
            try:
                src.backup(dst)
                dst.execute("PRAGMA journal_mode = DELETE")  # one self-contained file
                result = dst.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                dst.close()
        finally:
            src.close()
        if result != "ok":
            raise BackupError(f"the copy failed its integrity check: {result}")
        try:
            os.link(partial, destination)  # atomic, and never replaces a file
        except FileExistsError:
            raise BackupError(f"{destination} already exists; choose a new file") from None
        return destination.stat().st_size
    finally:
        partial.unlink(missing_ok=True)
        Path(f"{partial}-journal").unlink(missing_ok=True)


def run(argv: Sequence[str] | None = None, *, out: TextIO = sys.stdout) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.core.backup", description=__doc__.split("\n")[0]
    )
    parser.add_argument("destination", help="file to create with the backup")
    parser.add_argument("--db", help="SQLite file (default: SQLITE_PATH or data/koreai.db)")
    args = parser.parse_args(argv)
    if args.db is None:
        from app.core.config import Settings

        args.db = Settings().sqlite_path
    try:
        size = backup(args.db, args.destination)
    except (BackupError, sqlite3.Error, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Backed up {args.db} to {args.destination} ({size} bytes, integrity ok).", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(run())
