"""Online SQLite backup command (Phase 6 deployment workflows)."""

import io
import sqlite3

import pytest

from app.core.backup import BackupError, backup, run
from app.core.db import SQLiteDatabase
from app.security import APIKeyStore


def make_db(path):
    db = SQLiteDatabase(path)  # WAL mode, like the server
    issued = APIKeyStore(db).create("acme", "alice")
    return db, issued


def test_backup_copies_a_live_database_and_checks_it(tmp_path):
    db, issued = make_db(tmp_path / "data" / "koreai.db")
    try:
        destination = tmp_path / "backups" / "koreai.db"
        size = backup(db.path, destination)  # while the server's connection is open
    finally:
        db.close()

    assert size == destination.stat().st_size > 0
    copy = SQLiteDatabase(destination)
    try:
        keys = APIKeyStore(copy).list()
        assert [k.id for k in keys] == [issued.key.id]
    finally:
        copy.close()
    assert not (tmp_path / "backups" / "koreai.db-wal").exists()


def test_backup_never_overwrites(tmp_path):
    db, _ = make_db(tmp_path / "koreai.db")
    db.close()
    existing = tmp_path / "old.db"
    existing.write_bytes(b"keep me")
    with pytest.raises(BackupError, match="already exists"):
        backup(tmp_path / "koreai.db", existing)
    assert existing.read_bytes() == b"keep me"


def test_backup_needs_a_database(tmp_path):
    with pytest.raises(BackupError, match="no database"):
        backup(tmp_path / "missing.db", tmp_path / "copy.db")
    assert not (tmp_path / "missing.db").exists()


def test_command_line(tmp_path, capsys):
    db, _ = make_db(tmp_path / "koreai.db")
    db.close()
    out = io.StringIO()
    code = run([str(tmp_path / "b.db"), "--db", str(tmp_path / "koreai.db")], out=out)
    assert code == 0
    assert "integrity ok" in out.getvalue()
    with sqlite3.connect(tmp_path / "b.db") as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    assert run([str(tmp_path / "b.db"), "--db", str(tmp_path / "koreai.db")]) == 1
    assert "already exists" in capsys.readouterr().err


def test_command_line_uses_sqlite_path(tmp_path, monkeypatch):
    db, _ = make_db(tmp_path / "server.db")
    db.close()
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "server.db"))
    assert run([str(tmp_path / "copy.db")], out=io.StringIO()) == 0
