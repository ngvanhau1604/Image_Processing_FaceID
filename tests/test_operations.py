"""Regression tests run entirely on disposable fixtures."""
import csv
import re
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from smartdoor import preflight
from smartdoor.hardware import make_tls
from smartdoor.protocol import BENCH_REST, WINDOW, PULSE
from smartdoor.server import create_app
from smartdoor.setup import provision
from smartdoor.storage import Store
from smartdoor.trials import append_visit, visit
from smartdoor.vision import revision


def test_legacy_upgrade_idempotent_and_rollback(tmp_path):
    raw = sqlite3.connect(tmp_path / "smartdoor.db")
    raw.executescript("""
        CREATE TABLE events (id INTEGER PRIMARY KEY, device TEXT, boot TEXT, request TEXT, time INTEGER,
                             person INTEGER, decision TEXT, reason TEXT, actor TEXT, execution TEXT,
                             pulse_ms INTEGER, score REAL, runner_up REAL);
        INSERT INTO events(id,device,request,time,decision,reason) VALUES(23,'door-kit','old',1,'DENIED','no_face');
    """)
    raw.close()
    for _ in range(2):
        store = Store(tmp_path)
        with store.transaction() as db:
            assert db.execute("SELECT request FROM events WHERE id=23").fetchone()[0] == "old"
            assert revision(db) == 0
        with pytest.raises(RuntimeError), store.transaction() as db:
            db.execute("INSERT INTO people VALUES(1,'A','Sample',1)")
            db.execute(
                "INSERT INTO templates(id,person,profile,vector) VALUES(1,1,'fixture',?)",
                (bytes(512),),
            )
            assert revision(db) == 1
            raise RuntimeError("abort")
        with store.transaction(False) as db:
            assert revision(db) == 0


def test_private_preflight_checks_hostname_before_binding(tmp_path):
    store = Store(tmp_path)
    provision(store, "fixture", "testing-only-pass")
    make_tls(tmp_path, "192.168.20.5")
    with patch.object(preflight.Vision, "load"), patch("smartdoor.preflight.socket.socket") as sock:
        preflight.check(tmp_path, "192.168.20.5")
        sock.return_value.__enter__.return_value.bind.assert_called_once_with(("192.168.20.5", 8443))
        with pytest.raises(preflight.ssl.SSLCertVerificationError):
            preflight.check(tmp_path, "192.168.20.6")


def test_trial_rollup_distinguishes_command_from_physical_observation(tmp_path):
    store = Store(tmp_path)
    provision(store, "fixture", "testing-only-pass")
    with store.transaction() as db:
        db.execute("INSERT INTO people VALUES(1,'A','Sample',1)")
        db.executemany("""INSERT INTO events(device,request,boot,time,decision,reason,person)
                          VALUES ('door-kit',?,'b',1,?,?,1)""",
                       [("1", "DENIED", "confirm_face"), ("2", "GRANTED", "authorized"),
                        ("3", "DENIED", "block_active")])
    data = ("authorized", "A", "s1", "fixture")
    row, grants = visit(store, "door-kit", 0, *data)
    assert row["request"] == "2" and row["recognized_code"] == "A" and len(grants) == 1
    assert row["bolt_opened"] == row["pulse"] == "unobserved"
    path = tmp_path / "trials.csv"
    append_visit(path, row, True)
    with pytest.raises(ValueError):
        append_visit(path, row, True)
    no_response, grants = visit(store, "door-kit", 3, *data)
    assert no_response["result"] == "TIMEOUT" and not grants
    append_visit(path, no_response, True)
    with path.open(encoding="utf8") as source:
        assert len(list(csv.DictReader(source))) == 2


def test_rejected_password_not_reflected(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        secret = "fixture" * 60
        reply = client.post("/api/v1/login", json={"username": "fixture", "password": secret})
        assert reply.status_code == 422 and secret not in reply.text


def test_command_constants_agree():
    path = Path(__file__).resolve().parents[1] / "firmware/smart_door/smart_door.ino"
    text = path.read_text(encoding="utf8")
    for key, value in [("PULSE_MS", PULSE), ("MIN_OFF_MS", BENCH_REST), ("WINDOW_MS", WINDOW)]:
        assert int(re.search(rf"\b{key} = (\d+);", text)[1]) == value


def test_visit_stats_distribution_and_old_csv_migration(tmp_path):
    store = Store(tmp_path)
    provision(store, "fixture", "testing-only-pass")
    with store.transaction() as db:
        db.execute("INSERT INTO people VALUES(1,'A','Sample',1)")
        db.executemany(
            """INSERT INTO events(device,request,boot,time,decision,reason,person,score,runner_up,liveness_status)
               VALUES ('door-kit',?,'b',?,?,?,?,?,?,?)""",
            [("1", 1000, "DENIED", "no_face", None, None, None, None),
             ("2", 1500, "DENIED", "unknown", None, 0.70, 0.30, "live"),
             ("3", 2000, "DENIED", "confirm_face", 1, 0.75, 0.31, "live"),
             ("4", 2600, "GRANTED", "authorized", 1, 0.74, 0.29, "live")])
    row, grants = visit(store, "door-kit", 0, "authorized", "A", "s1", "fixture")
    assert row["frames_total"] == "4" and row["frames_valid"] == "3"
    assert row["score_best"] == "0.7500" and row["score_median"] == "0.7400"
    assert row["frames_ge_threshold_pct"] == "66.7"
    assert row["margin_min"] == "0.4000" and row["liveness"] == "live"
    assert row["time_to_grant_ms"] == "1100"
    # A pre-measurement CSV is padded, not rejected or truncated.
    path = tmp_path / "trials.csv"
    path.write_text("request,scenario,session,condition,expected_code,recognized_code,result,pulse,pulse_ms,latency_ms,bolt_opened,open_ms,evidence_ref,auth_ms\n"
                    "old,authorized,s0,fixture,A,A,GRANTED,unobserved,,,,,,\n", encoding="utf8")
    append_visit(path, row, True)
    with path.open(encoding="utf-8-sig") as source:
        rows = list(csv.DictReader(source))
    assert [r["request"] for r in rows] == ["old", "4"]
    assert rows[0]["score_best"] == "" and rows[1]["score_best"] == "0.7500"
