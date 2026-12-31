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
