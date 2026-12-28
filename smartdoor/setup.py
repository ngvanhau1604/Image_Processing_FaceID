"""Provision local credentials. Never print a device key."""

import argparse
import getpass
import json
import os
import secrets
from .passwords import hash_password
from .storage import Store, audit, data_directory


def provision(store, username, password):
    if not 10 <= len(password) <= 256:
        raise ValueError("Mật khẩu cần 10–256 ký tự")
    with store.transaction() as db:
        if not db.execute("SELECT 1 FROM accounts WHERE username=?", (username,)).fetchone():
            db.execute("INSERT INTO accounts VALUES(?,?)", (username, hash_password(password)))
        for device, simulated in (("webcam-demo", 1), ("door-kit", 0)):
            db.execute(
                "INSERT OR IGNORE INTO devices(id,simulated,secret) VALUES(?,?,?)",
                (device, simulated, secrets.token_hex(32)),
            )
        audit(db, username, "setup", "local")
    # Export only the simulator key here. The hardware provisioning step is separate.
    with store.transaction(False) as db:
        key = db.execute("SELECT secret FROM devices WHERE id='webcam-demo'").fetchone()[0]
    path = store.folder / "simulator.json"
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w", encoding="utf8"
    ) as output:
        json.dump({"device": "webcam-demo", "secret": key}, output)
    return path


def reset_password(store, username, password):
    """Local operator recovery for an existing account; keep all device data."""
    if not 10 <= len(password) <= 256:
        raise ValueError("Mật khẩu cần 10–256 ký tự")
    encoded = hash_password(password)
    with store.transaction() as db:
        if not db.execute("SELECT 1 FROM accounts WHERE username=?", (username,)).fetchone():
            raise ValueError("Tài khoản không tồn tại")
        db.execute("UPDATE accounts SET password_hash=? WHERE username=?", (encoded, username))
        db.execute("DELETE FROM sessions WHERE username=?", (username,))
        audit(db, "local_operator", "reset_password", username)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", default="admin")
    parser.add_argument("--reset-password", action="store_true", help="Đặt lại mật khẩu tài khoản hiện có trên laptop")
    args = parser.parse_args()
    store = Store(data_directory())
    password = getpass.getpass("Mật khẩu quản trị (tối thiểu 10 ký tự): ")
    if args.reset_password:
        if password != getpass.getpass("Nhập lại mật khẩu mới: "):
            parser.error("Hai mật khẩu không khớp")
        try:
            reset_password(store, args.username, password)
        except ValueError as exc:
            parser.error(str(exc))
        print("Đã đặt lại mật khẩu; đăng nhập lại với tài khoản", args.username)
    else:
        provision(store, args.username, password)
        print("Đã khởi tạo tại", store.folder)


if __name__ == "__main__":
    main()
