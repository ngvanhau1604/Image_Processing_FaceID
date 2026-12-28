import pytest

from smartdoor.passwords import verify_password
from smartdoor.setup import provision, reset_password
from smartdoor.storage import Store


def test_recovery_preserves_device_keys_and_revokes_only_target_sessions(tmp_path):
    store = Store(tmp_path)
    provision(store, "admin", "fixture-password-old")
    provision(store, "other", "fixture-other-password")
    with store.transaction() as db:
        before = dict(db.execute("SELECT id, secret FROM devices").fetchall())
        db.executemany("INSERT INTO sessions VALUES(?,?,?)",
                       [("a", "admin", 10000), ("b", "other", 10000)])
        db.execute("INSERT INTO people(code,name,consent) VALUES('P1','fixture',1)")
    reset_password(store, "admin", "fixture-password-new")
    with store.transaction(False) as db:
        assert dict(db.execute("SELECT id, secret FROM devices").fetchall()) == before
        stored = db.execute("SELECT password_hash FROM accounts WHERE username='admin'").fetchone()[0]
        assert verify_password("fixture-password-new", stored)
        assert not verify_password("fixture-password-old", stored)
        assert db.execute("SELECT username FROM sessions").fetchone()[0] == "other"
        assert db.execute("SELECT code FROM people").fetchone()[0] == "P1"


def test_recovery_does_not_create_accounts(tmp_path):
    store = Store(tmp_path)
    with pytest.raises(ValueError, match="không tồn tại"):
        reset_password(store, "unknown", "fixture-password")
    with pytest.raises(ValueError, match="10"):
        reset_password(store, "unknown", "short")
