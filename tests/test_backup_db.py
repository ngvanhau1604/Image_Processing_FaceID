import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from backup_db import backup  # noqa: E402


def test_backup_api_copy_matches_source(tmp_path):
    source = tmp_path / "smartdoor.db"
    conn = sqlite3.connect(source)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t(x)")
    conn.executemany("INSERT INTO t VALUES(?)", [(i,) for i in range(25)])
    conn.commit()
    result = backup(source, tmp_path / "copy" / "smartdoor.db")
    conn.close()
    assert result["integrity"] == "ok"
    assert result["source_counts"] == result["backup_counts"] == {"t": 25}
    assert len(result["sha256"]) == 64


def test_backup_restores_into_working_store(tmp_path):
    from smartdoor.storage import Store

    (tmp_path / "live").mkdir()
    source = Store(tmp_path / "live")
    with source.transaction() as db:
        db.execute("INSERT INTO people(code,name,consent) VALUES('A','An',1)")
        db.execute("INSERT INTO audit(time,actor,action,subject) VALUES(1,'admin','login','local')")
    result = backup(tmp_path / "live" / "smartdoor.db",
                    tmp_path / "restored" / "smartdoor.db")
    assert result["integrity"] == "ok" and result["foreign_key_violations"] == 0
    restored = Store(tmp_path / "restored")
    with restored.transaction() as db:
        assert db.execute("SELECT code,name FROM people").fetchall()[0][:] == ("A", "An")
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        # Restored store is writable and ids continue, never reuse.
        first = db.execute("SELECT MAX(id) FROM audit").fetchone()[0]
        db.execute("DELETE FROM audit WHERE id=?", (first,))
        second = db.execute(
            "INSERT INTO audit(time,actor,action,subject) VALUES(2,'admin','logout','local')"
        ).lastrowid
        assert second > first
