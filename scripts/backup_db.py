"""Back up the Smart Door database with the SQLite backup API.

Copying only smartdoor.db while WAL is active can silently lose recent
transactions, so this is the supported backup path. It verifies the copy
(integrity + table counts) and prints its SHA-256.
"""
import hashlib
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from smartdoor.storage import data_directory  # noqa: E402


def counts(conn):
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}


def backup(source, destination):
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(destination)
    try:
        src.backup(dst)
        result = {
            "source_counts": counts(src),
            "backup_counts": counts(dst),
            "integrity": dst.execute("PRAGMA integrity_check").fetchone()[0],
        }
    finally:
        dst.close()
        src.close()
    if result["integrity"] != "ok" or result["source_counts"] != result["backup_counts"]:
        raise SystemExit(f"Backup verification failed: {result}")
    result["path"] = str(destination)
    result["sha256"] = hashlib.sha256(destination.read_bytes()).hexdigest()
    result["size"] = destination.stat().st_size
    return result


def main():
    data = data_directory()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    destination = data / "backups" / f"backup-{stamp}" / "smartdoor.db"
    print(json.dumps(backup(data / "smartdoor.db", destination), ensure_ascii=False))


if __name__ == "__main__":
    main()
