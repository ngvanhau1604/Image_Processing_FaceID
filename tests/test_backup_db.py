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


def test_legacy_id_migration_with_dependent_trigger(tmp_path):
    from smartdoor.storage import Store

    folder = tmp_path / "legacy"
    folder.mkdir()
    raw = sqlite3.connect(folder / "smartdoor.db")
    raw.executescript("""
        CREATE TABLE people (id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE, name TEXT NOT NULL, consent INTEGER NOT NULL);
        CREATE TABLE templates (id INTEGER PRIMARY KEY,
            person INTEGER NOT NULL REFERENCES people, profile TEXT NOT NULL,
            vector BLOB NOT NULL, session INTEGER);
        CREATE TABLE enrollment_sessions (id INTEGER PRIMARY KEY,
            person INTEGER NOT NULL REFERENCES people, created_at INTEGER NOT NULL,
            label TEXT NOT NULL DEFAULT 'thuong', profile TEXT NOT NULL,
            sample_count INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
            source TEXT NOT NULL DEFAULT 'web', bins TEXT NOT NULL DEFAULT '[]',
            mode TEXT NOT NULL DEFAULT 'manual');
        CREATE TABLE pending_enrollments (id INTEGER PRIMARY KEY,
            person INTEGER NOT NULL REFERENCES people, device TEXT NOT NULL,
            label TEXT NOT NULL, mode TEXT NOT NULL, bins TEXT NOT NULL,
            sample_count INTEGER NOT NULL, state TEXT NOT NULL,
            created_at INTEGER NOT NULL, expires INTEGER NOT NULL,
            test_expires INTEGER, approved_until INTEGER,
            gallery_revision INTEGER, test_stats TEXT);
        CREATE TABLE audit (id INTEGER PRIMARY KEY, time INTEGER NOT NULL,
            actor TEXT NOT NULL, action TEXT NOT NULL, subject TEXT NOT NULL);
        CREATE TABLE events (id INTEGER PRIMARY KEY, device TEXT NOT NULL,
            boot TEXT NOT NULL, request TEXT NOT NULL, time INTEGER NOT NULL,
            person INTEGER REFERENCES people, decision TEXT NOT NULL,
            reason TEXT NOT NULL, actor TEXT, execution TEXT, pulse_ms INTEGER,
            score REAL, runner_up REAL, person_name TEXT, person_code TEXT,
            person_history_id INTEGER, UNIQUE(device,request));
        CREATE TRIGGER revision_people_UPDATE AFTER UPDATE OF consent ON people
        WHEN OLD.consent != NEW.consent AND EXISTS
            (SELECT 1 FROM templates WHERE person=OLD.id)
        BEGIN SELECT 1; END;
        INSERT INTO people VALUES(1,'A','An',1);
        INSERT INTO enrollment_sessions(id,person,created_at,profile,sample_count)
            VALUES(7,1,1,'p',1);
        INSERT INTO templates VALUES(3,1,'p',x'00',7);
    """)
    raw.commit(); raw.close()
    store = Store(folder)
    with store.transaction() as db:
        for table in ("templates", "enrollment_sessions", "pending_enrollments",
                      "audit", "events"):
            sql = db.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                (table,)).fetchone()[0]
            assert "AUTOINCREMENT" in sql.upper(), table
        assert db.execute("SELECT COUNT(*) FROM templates").fetchone()[0] == 1
        assert db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' "
            "AND name='revision_people_UPDATE'").fetchone()[0] == 1
        db.execute("DELETE FROM enrollment_sessions WHERE id=7")
        new_id = db.execute(
            "INSERT INTO enrollment_sessions(person,created_at,profile) "
            "VALUES(1,2,'p')").lastrowid
        assert new_id > 7
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
