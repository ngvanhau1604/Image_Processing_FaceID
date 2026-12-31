import threading
import time

from smartdoor.storage import Store


def test_store_uses_wal_and_reader_does_not_block_writer(tmp_path):
    store = Store(tmp_path)
    with store.transaction(False) as db:
        mode = db.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode == "wal"
        # Hold the read transaction open while a writer commits; with WAL
        # this must not wait for the reader to finish.
        done = []

        def write():
            started = time.monotonic()
            with store.transaction() as wdb:
                wdb.execute(
                    "INSERT INTO people(code,name,consent) VALUES('wal1','Wal',1)"
                )
            done.append(time.monotonic() - started)

        thread = threading.Thread(target=write)
        thread.start()
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert done and done[0] < 2
