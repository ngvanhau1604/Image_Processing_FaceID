"""Local state for one door. All business mutations use a single SQLite transaction."""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import URL, create_engine, event
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[1]


def data_directory():
    default = Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "share") / "FaceID-SmartDoor"
    from dotenv import dotenv_values

    override = os.getenv("SMARTDOOR_HOME") or dotenv_values(ROOT / ".env").get("SMARTDOOR_HOME")
    folder = Path(override or default).expanduser().resolve()
    forbidden = [
        ROOT,
        *(Path(v).resolve() for k, v in os.environ.items() if k.lower().startswith("onedrive") and v),
    ]
    if any(folder.is_relative_to(base) for base in forbidden) or any(
        p.lower().startswith("onedrive") for p in folder.parts
    ):
        raise ValueError("SMARTDOOR_HOME must be outside Git and OneDrive")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (username TEXT PRIMARY KEY, password_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (digest TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES accounts, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS people (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL, consent INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS devices (id TEXT PRIMARY KEY, simulated INTEGER NOT NULL, secret TEXT NOT NULL,
    boot TEXT, last_seen INTEGER, held INTEGER NOT NULL DEFAULT 0, empty_since INTEGER,
    threshold REAL, margin REAL, profile TEXT, calibration TEXT, manual_until INTEGER, manual_actor TEXT);
CREATE TABLE IF NOT EXISTS served (
    device TEXT NOT NULL REFERENCES devices, person INTEGER NOT NULL REFERENCES people,
    absent_since INTEGER, PRIMARY KEY(device,person));
CREATE TABLE IF NOT EXISTS permissions (person INTEGER NOT NULL REFERENCES people, device TEXT NOT NULL REFERENCES devices,
    PRIMARY KEY(person, device));
CREATE TABLE IF NOT EXISTS templates (id INTEGER PRIMARY KEY AUTOINCREMENT, person INTEGER NOT NULL REFERENCES people,
    profile TEXT NOT NULL, vector BLOB NOT NULL, session INTEGER, bin TEXT,
    quality REAL NOT NULL DEFAULT 0, diagnostics TEXT);
CREATE TABLE IF NOT EXISTS enrollment_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, person INTEGER NOT NULL REFERENCES people,
    created_at INTEGER NOT NULL, label TEXT NOT NULL DEFAULT 'thuong', profile TEXT NOT NULL,
    sample_count INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'web', bins TEXT NOT NULL DEFAULT '[]', mode TEXT NOT NULL DEFAULT 'manual',
    diagnostics TEXT, health TEXT NOT NULL DEFAULT 'unknown', health_reason TEXT, health_at INTEGER);
CREATE TABLE IF NOT EXISTS gallery_state (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL);
INSERT OR IGNORE INTO gallery_state VALUES(1,0);
CREATE TABLE IF NOT EXISTS calibration_history (
    id INTEGER PRIMARY KEY, device TEXT NOT NULL REFERENCES devices, revision INTEGER NOT NULL,
    threshold REAL, margin REAL, profile TEXT, calibration TEXT);
CREATE TABLE IF NOT EXISTS enrollments (device TEXT PRIMARY KEY REFERENCES devices, person INTEGER NOT NULL UNIQUE REFERENCES people,
    expires INTEGER NOT NULL, target INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS drafts (id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT NOT NULL REFERENCES enrollments(device) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL, profile TEXT NOT NULL, vector BLOB NOT NULL, bin TEXT,
    quality REAL NOT NULL DEFAULT 0, diagnostics TEXT, UNIQUE(device,fingerprint));
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT NOT NULL REFERENCES devices, boot TEXT NOT NULL,
    request TEXT NOT NULL, time INTEGER NOT NULL, person INTEGER REFERENCES people, decision TEXT NOT NULL,
    reason TEXT NOT NULL, actor TEXT, execution TEXT, pulse_ms INTEGER, score REAL, runner_up REAL,
    person_name TEXT, person_code TEXT, person_history_id INTEGER, diagnostics TEXT,
    UNIQUE(device,request));
CREATE INDEX IF NOT EXISTS events_device_id ON events(device,id);
CREATE INDEX IF NOT EXISTS events_grants ON events(device,id) WHERE decision='GRANTED';
CREATE INDEX IF NOT EXISTS events_device_reason ON events(device,reason,id);
CREATE TABLE IF NOT EXISTS event_faces (
    event INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, person INTEGER REFERENCES people, reason TEXT NOT NULL,
    person_name TEXT, person_code TEXT, person_history_id INTEGER,
    PRIMARY KEY(event,position));
CREATE INDEX IF NOT EXISTS faces_person ON event_faces(person,event);
CREATE TABLE IF NOT EXISTS receipts (device TEXT NOT NULL, request TEXT NOT NULL, nonce TEXT NOT NULL, time INTEGER NOT NULL,
    PRIMARY KEY(device,request), UNIQUE(device,nonce));
CREATE INDEX IF NOT EXISTS receipt_time ON receipts(time);
CREATE TABLE IF NOT EXISTS browser_enrollments (
 token_hash TEXT PRIMARY KEY, person INTEGER NOT NULL REFERENCES people, device TEXT NOT NULL REFERENCES devices,
 admin_session TEXT NOT NULL, lease_hash TEXT NOT NULL, created_at INTEGER NOT NULL, expires INTEGER NOT NULL,
 target INTEGER NOT NULL, label TEXT NOT NULL, mode TEXT NOT NULL, last_seq INTEGER NOT NULL DEFAULT 0,
 last_frame_at INTEGER NOT NULL DEFAULT 0, last_idempotency TEXT, last_result TEXT, frame_count INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS browser_drafts (id INTEGER PRIMARY KEY AUTOINCREMENT,
 session TEXT NOT NULL REFERENCES browser_enrollments(token_hash) ON DELETE CASCADE,
 fingerprint TEXT NOT NULL, vector BLOB NOT NULL, bin TEXT, quality REAL NOT NULL DEFAULT 0,
 diagnostics TEXT, alt_vector BLOB, alt_diagnostics TEXT,
 UNIQUE(session,fingerprint));
CREATE TABLE IF NOT EXISTS pending_enrollments (id INTEGER PRIMARY KEY AUTOINCREMENT,
 person INTEGER NOT NULL REFERENCES people, device TEXT NOT NULL REFERENCES devices,
 label TEXT NOT NULL, mode TEXT NOT NULL, bins TEXT NOT NULL, sample_count INTEGER NOT NULL,
 state TEXT NOT NULL, created_at INTEGER NOT NULL, expires INTEGER NOT NULL,
 test_expires INTEGER, approved_until INTEGER, gallery_revision INTEGER, test_stats TEXT);
CREATE TABLE IF NOT EXISTS pending_templates (id INTEGER PRIMARY KEY AUTOINCREMENT,
 pending INTEGER NOT NULL REFERENCES pending_enrollments(id) ON DELETE CASCADE,
 vector BLOB NOT NULL, bin TEXT, quality REAL NOT NULL DEFAULT 0, diagnostics TEXT,
 alt_vector BLOB, alt_diagnostics TEXT);
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY AUTOINCREMENT, time INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, subject TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS phone_enrollment_cycles (
 person INTEGER PRIMARY KEY REFERENCES people, device TEXT NOT NULL REFERENCES devices,
 attempt_count INTEGER NOT NULL DEFAULT 0, awaiting_session INTEGER,
 awaiting_since INTEGER, must_use_esp32 INTEGER NOT NULL DEFAULT 0,
 failure_frames INTEGER NOT NULL DEFAULT 0, failure_scores TEXT NOT NULL DEFAULT '[]',
 last_failure_at INTEGER, last_failure TEXT, updated_at INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS ambiguous_visits (
 id INTEGER PRIMARY KEY AUTOINCREMENT, person INTEGER NOT NULL REFERENCES people,
 device TEXT NOT NULL REFERENCES devices, awaiting_session INTEGER NOT NULL,
 created_at INTEGER NOT NULL, frames INTEGER NOT NULL, scores TEXT NOT NULL,
 candidate INTEGER, state TEXT NOT NULL DEFAULT 'pending',
 decided_by TEXT, decided_at INTEGER);
"""


class Store:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.engine = create_engine(
            URL.create("sqlite", database=str(self.folder / "smartdoor.db")), poolclass=NullPool
        )

        @event.listens_for(self.engine, "connect")
        def setup(connection, _):
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA secure_delete=ON")
            connection.execute("PRAGMA busy_timeout=8000")
            # WAL lets history readers run without blocking the verify writer.
            connection.execute("PRAGMA journal_mode=WAL")

        with self.transaction() as db:
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    db.execute(statement)
            # DDL is outside the semicolon-split schema because triggers contain statements.
            for table, actions in (("templates", ("INSERT", "UPDATE", "DELETE")),
                                   ("people", ("UPDATE OF consent", "DELETE"))):
                for action in actions:
                    condition = "WHEN OLD.consent != NEW.consent AND EXISTS (SELECT 1 FROM templates WHERE person=OLD.id)" if "consent" in action else ""
                    db.execute(f"""CREATE TRIGGER IF NOT EXISTS revision_{table}_{action.split()[0]}
                                AFTER {action} ON {table} {condition}
                                BEGIN UPDATE gallery_state SET revision=revision+1 WHERE id=1; END""")
            columns = {r[1] for r in db.execute("PRAGMA table_info(events)")}
            for column, kind in (("candidate", "INTEGER"), ("profile", "TEXT"), ("frame_digest", "TEXT"), ("face_count", "INTEGER"),
                                 ("stopped_at", "INTEGER"), ("sent_at", "INTEGER"), ("gallery_revision", "INTEGER"),
                                 ("liveness_status", "TEXT"), ("liveness_score", "REAL"), ("liveness_mode", "TEXT"),
                                 ("person_name", "TEXT"), ("person_code", "TEXT"), ("person_history_id", "INTEGER"),
                                 ("session_scores", "TEXT"), ("winning_session", "INTEGER"),
                                 ("winning_label", "TEXT"), ("diagnostics", "TEXT")):
                if column not in columns:
                    db.execute(f"ALTER TABLE events ADD COLUMN {column} {kind}")

            for table, cols in (("devices", (("pause_mode","TEXT"),("pause_started_at","INTEGER"),("pause_until","INTEGER"),("pause_actor","TEXT"))),
                                ("templates", (("session","INTEGER"),("bin","TEXT"),
                                               ("quality","REAL NOT NULL DEFAULT 0"),("diagnostics","TEXT"))),
                                ("enrollment_sessions", (("diagnostics","TEXT"),
                                                         ("health","TEXT NOT NULL DEFAULT 'unknown'"),
                                                         ("health_reason","TEXT"),("health_at","INTEGER"))),
                                ("browser_drafts", (("diagnostics","TEXT"),("alt_vector","BLOB"),
                                                    ("alt_diagnostics","TEXT"))),
                                ("pending_templates", (("diagnostics","TEXT"),("alt_vector","BLOB"),
                                                       ("alt_diagnostics","TEXT"))),
                                ("event_faces", (("person_name","TEXT"),("person_code","TEXT"),("person_history_id","INTEGER"))),
                                ("enrollments", (("label","TEXT NOT NULL DEFAULT 'thuong'"),("mode","TEXT NOT NULL DEFAULT 'manual'"),("started_at","INTEGER"))),
                                ("drafts", (("bin","TEXT"),("quality","REAL NOT NULL DEFAULT 0"),
                                            ("diagnostics","TEXT"))),
                                ("phone_enrollment_cycles", (("ambiguous_frames","INTEGER NOT NULL DEFAULT 0"),("ambiguous_scores","TEXT NOT NULL DEFAULT '[]'")))):
                have={x[1] for x in db.execute(f"PRAGMA table_info({table})")}
                for col,kind in cols:
                    if col not in have:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
            # History snapshots: deleting a person removes samples/permission
            # but must keep door history readable with the person's name/code.
            for table in ("events", "event_faces"):
                db.execute(f"""UPDATE {table} SET
                    person_name=COALESCE(person_name,(SELECT name FROM people WHERE id={table}.person)),
                    person_code=COALESCE(person_code,(SELECT code FROM people WHERE id={table}.person)),
                    person_history_id=COALESCE(person_history_id,person)
                    WHERE person IS NOT NULL AND (person_name IS NULL OR person_code IS NULL OR person_history_id IS NULL)""")
            # Migration: existing templates become one active session per person.
            _mig_rev=db.execute("SELECT revision FROM gallery_state WHERE id=1").fetchone()[0]
            _mig_devices=db.execute("SELECT id,calibration FROM devices WHERE calibration IS NOT NULL").fetchall()
            for person, profile, n in db.execute("SELECT person,profile,COUNT(*) FROM templates WHERE session IS NULL GROUP BY person,profile").fetchall():
                sid=db.execute("INSERT INTO enrollment_sessions(person,created_at,label,profile,sample_count,active,source) VALUES(?,?, 'thuong',?,?,1,'migration')",(person,now_ms(),profile,n)).lastrowid
                db.execute("UPDATE templates SET session=? WHERE person=? AND profile=? AND session IS NULL",(sid,person,profile))
            _new_rev=db.execute("SELECT revision FROM gallery_state WHERE id=1").fetchone()[0]
            if _new_rev!=_mig_rev:
                import json as _json
                for _did,_cal in _mig_devices:
                    try:
                        _meta=_json.loads(_cal or "{}")
                    except Exception:
                        continue
                    if isinstance(_meta,dict) and _meta.get("gallery_revision")==_mig_rev:
                        _meta["gallery_revision"]=_new_rev
                        _meta["migrated_sessions_at"]=now_ms()
                        db.execute("UPDATE devices SET calibration=? WHERE id=?",(_json.dumps(_meta),_did))
            db.execute("CREATE INDEX IF NOT EXISTS event_time ON events(device,time)")
            db.execute("CREATE INDEX IF NOT EXISTS template_owner ON templates(person,profile)")
            db.execute("CREATE INDEX IF NOT EXISTS frame_seen ON events(device,frame_digest,time) "
                       "WHERE frame_digest IS NOT NULL")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS ambiguous_pending "
                       "ON ambiguous_visits(person,awaiting_session) WHERE state='pending'")
        self._ensure_people_autoincrement()
        self._ensure_autoincrement_ids()

    def _ensure_autoincrement_ids(self):
        """Identity-bearing ids must never be reused after deletion.

        A reused enrollment-session id could be mistaken for the session a
        phone cycle is awaiting; a reused pending/audit/event id would merge
        unrelated history. Rebuild legacy tables once, preserving rows,
        indexes, triggers and the highest id ever referenced.
        """
        tables = ("templates", "enrollment_sessions", "pending_enrollments",
                  "audit", "events")
        refs = {
            "enrollment_sessions": (("templates", "session"),
                                    ("phone_enrollment_cycles", "awaiting_session"),
                                    ("ambiguous_visits", "awaiting_session")),
            "pending_enrollments": (("pending_templates", "pending"),),
            "events": (("event_faces", "event"),),
        }
        connection = self.engine.raw_connection()
        try:
            db = connection.driver_connection
            legacy = []
            for table in tables:
                row = db.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                    (table,)).fetchone()
                if row and "AUTOINCREMENT" not in (row[0] or "").upper():
                    legacy.append((table, row[0]))
            if not legacy:
                return
            db.execute("PRAGMA foreign_keys=OFF")
            try:
                db.execute("BEGIN IMMEDIATE")
                # Triggers on other tables may reference a table being
                # rebuilt (revision_people_* reads templates); SQLite
                # validates them during RENAME and blocks the migration.
                dependent = db.execute(
                    "SELECT name,sql FROM sqlite_master WHERE type='trigger' "
                    "AND sql IS NOT NULL").fetchall()
                dependent = [(n, q) for n, q in dependent
                             if any(t in q for t, _ in legacy)]
                for name, _q in dependent:
                    db.execute(f'DROP TRIGGER IF EXISTS "{name}"')
                for table, sql in legacy:
                    objects = db.execute(
                        "SELECT type,name,sql FROM sqlite_master WHERE tbl_name=? "
                        "AND type IN ('index','trigger') AND sql IS NOT NULL",
                        (table,)).fetchall()
                    seq = db.execute(
                        f"SELECT COALESCE(MAX(id),0) FROM {table}").fetchone()[0]
                    for ref_table, ref_col in refs.get(table, ()):
                        try:
                            seq = max(seq, db.execute(
                                f"SELECT COALESCE(MAX({ref_col}),0) FROM {ref_table}"
                            ).fetchone()[0] or 0)
                        except Exception:
                            pass
                    new_sql = sql.replace(
                        f"CREATE TABLE {table}", f"CREATE TABLE {table}_new", 1)
                    new_sql = new_sql.replace(
                        "id INTEGER PRIMARY KEY", "id INTEGER PRIMARY KEY AUTOINCREMENT", 1)
                    db.execute(new_sql)
                    db.execute(f"INSERT INTO {table}_new SELECT * FROM {table}")
                    db.execute(f"DROP TABLE {table}")
                    db.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
                    for _type, _name, obj_sql in objects:
                        if _type == "trigger" and any(
                                _name == n for n, _q in dependent):
                            continue
                        db.execute(obj_sql)
                    db.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
                    db.execute(
                        "INSERT INTO sqlite_sequence(name,seq) VALUES(?,?)",
                        (table, seq))
                for _name, trigger_sql in dependent:
                    db.execute(trigger_sql)
                violations = db.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise RuntimeError(f"id migration broke foreign keys: {violations}")
                db.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                db.execute("PRAGMA foreign_keys=ON")
        finally:
            connection.close()

    def _ensure_people_autoincrement(self):
        """Person ids must never be reused: deleted people's door history
        keeps the old id as its snapshot key, so a re-registered person
        inheriting that id would merge two people's histories."""
        connection = self.engine.raw_connection()
        try:
            db = connection.driver_connection
            row = db.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='people'"
            ).fetchone()
            if row and "AUTOINCREMENT" in (row[0] or "").upper():
                return
            db.execute("PRAGMA foreign_keys=OFF")
            try:
                db.execute("BEGIN IMMEDIATE")
                seq = db.execute(
                    """SELECT MAX(x) FROM (
                           SELECT COALESCE(MAX(id),0) x FROM people
                           UNION ALL SELECT COALESCE(MAX(person_history_id),0) FROM events
                           UNION ALL SELECT COALESCE(MAX(person_history_id),0) FROM event_faces)"""
                ).fetchone()[0]
                db.execute(
                    "CREATE TABLE people_new (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "code TEXT NOT NULL UNIQUE, name TEXT NOT NULL, consent INTEGER NOT NULL)"
                )
                db.execute("INSERT INTO people_new(id,code,name,consent) SELECT id,code,name,consent FROM people")
                db.execute("DROP TABLE people")
                db.execute("ALTER TABLE people_new RENAME TO people")
                db.execute("DELETE FROM sqlite_sequence WHERE name='people'")
                db.execute(
                    "INSERT INTO sqlite_sequence(name,seq) VALUES('people',?)", (seq,)
                )
                # Dropping the old table dropped its revision triggers.
                db.execute("""CREATE TRIGGER IF NOT EXISTS revision_people_UPDATE
                            AFTER UPDATE OF consent ON people
                            WHEN OLD.consent != NEW.consent AND EXISTS (SELECT 1 FROM templates WHERE person=OLD.id)
                            BEGIN UPDATE gallery_state SET revision=revision+1 WHERE id=1; END""")
                db.execute("""CREATE TRIGGER IF NOT EXISTS revision_people_DELETE
                            AFTER DELETE ON people
                            BEGIN UPDATE gallery_state SET revision=revision+1 WHERE id=1; END""")
                violations = db.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise RuntimeError(f"people migration broke foreign keys: {violations}")
                db.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                db.execute("PRAGMA foreign_keys=ON")
        finally:
            connection.close()

    @contextmanager
    def transaction(self, write=True):
        connection = self.engine.raw_connection()
        try:
            db = connection.driver_connection
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()


def now_ms():
    from time import time_ns

    return time_ns() // 1_000_000


def audit(db, actor, action, subject):
    db.execute(
        "INSERT INTO audit(time,actor,action,subject) VALUES(?,?,?,?)",
        (now_ms(), actor, action, str(subject)),
    )
