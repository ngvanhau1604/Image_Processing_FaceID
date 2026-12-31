import threading
from types import SimpleNamespace

from smartdoor.access import _group_visits, _history_visits, _visit_event_rows
from smartdoor.storage import Store


def seed(store):
    with store.transaction() as db:
        db.execute(
            "INSERT INTO devices(id,simulated,secret,boot) VALUES('door-kit',0,'x','b')"
        )
        db.execute("INSERT INTO people(id,code,name,consent) VALUES(1,'an','An',1)")
        db.execute("INSERT INTO people(id,code,name,consent) VALUES(2,'be','Be',1)")


def add_event(store, request, time, decision, reason, person=None, faces=()):
    with store.transaction() as db:
        event = db.execute(
            """INSERT INTO events(device,boot,request,time,person,decision,reason,execution)
               VALUES('door-kit','b',?,?,?,?,?,?)""",
            (
                request,
                time,
                person,
                decision,
                reason,
                "pending" if decision == "GRANTED" else None,
            ),
        ).lastrowid
        db.executemany(
            "INSERT INTO event_faces(event,position,person,reason) VALUES(?,?,?,?)",
            [(event, i, face_person, face_reason)
             for i, (face_person, face_reason) in enumerate(faces)],
        )
    return event


def fresh_visits(store, person=None):
    with store.transaction(False) as db:
        rows = _visit_event_rows(db, "door-kit")
    return len(rows), _group_visits(rows, person)


def comparable(visits):
    return [
        (
            v["id"], v["outcome"], v["cause"], v["tailgating"],
            v["visit_start"], v["visit_end"], v["frame_count"],
            tuple(sorted(p["id"] for p in v["people"])),
            v.get("execution"), v.get("pulse_ms"),
        )
        for v in visits
    ]


def test_history_cache_incremental_matches_legacy_grouping(tmp_path):
    store = Store(tmp_path)
    seed(store)
    state = SimpleNamespace(history_cache={}, history_cache_lock=threading.Lock())
    add_event(store, "r1", 0, "DENIED", "unknown", faces=[(None, "unknown")])

    count, visits = _history_visits(state, store, "door-kit", None, None, None)
    assert (count, comparable(visits)) == (
        fresh_visits(store)[0], comparable(fresh_visits(store)[1]))

    # A later grant with an unknown second face must appear incrementally,
    # including the tailgating warning and person drill-down.
    grant = add_event(
        store, "r2", 10_000, "GRANTED", "authorized", person=1,
        faces=[(1, "permitted"), (None, "unknown")],
    )
    count, visits = _history_visits(state, store, "door-kit", None, None, None)
    assert count == 2
    assert comparable(visits) == comparable(fresh_visits(store)[1])
    assert visits[-1]["tailgating"] is True
    _, person_visits = _history_visits(state, store, "door-kit", None, None, 1)
    assert [v["id"] for v in person_visits] == [grant]

    # Filtered-out reasons still advance the scan cursor.
    excluded = add_event(store, "r-no-face", 12_000, "DENIED", "no_face")
    count, _ = _history_visits(state, store, "door-kit", None, None, None)
    assert count == 2
    assert state.history_cache["last_id"] == excluded

    # ACK mutates the existing grant row; the next poll must refresh it
    # without needing a full rebuild.
    with store.transaction() as db:
        db.execute(
            "UPDATE events SET execution='stopped',pulse_ms=3990,stopped_at=14000 "
            "WHERE id=?",
            (grant,),
        )
    _, visits = _history_visits(state, store, "door-kit", None, None, None)
    assert visits[-1]["execution"] == "stopped"
    assert visits[-1]["pulse_ms"] == 3990
    assert comparable(visits) == comparable(fresh_visits(store)[1])


def test_history_cache_rebuilds_after_people_changes(tmp_path):
    store = Store(tmp_path)
    seed(store)
    state = SimpleNamespace(history_cache={}, history_cache_lock=threading.Lock())
    add_event(
        store, "r1", 0, "GRANTED", "authorized", person=1,
        faces=[(1, "permitted")],
    )
    _, visits = _history_visits(state, store, "door-kit", None, None, None)
    assert visits[0]["people"][0]["name"] == "An"

    with store.transaction() as db:
        db.execute("UPDATE people SET name='Anh' WHERE id=1")
        db.execute(
            "INSERT INTO audit(time,actor,action,subject) "
            "VALUES(1,'admin','update_person','1')"
        )
    _, visits = _history_visits(state, store, "door-kit", None, None, None)
    assert visits[0]["people"][0]["name"] == "Anh"
    assert comparable(visits) == comparable(fresh_visits(store)[1])

    # Mirror admin delete: event/face people are nulled before people delete.
    with store.transaction() as db:
        db.execute("UPDATE events SET person=NULL WHERE person=1")
        db.execute("UPDATE event_faces SET person=NULL WHERE person=1")
        db.execute("DELETE FROM people WHERE id=1")
        db.execute(
            "INSERT INTO audit(time,actor,action,subject) "
            "VALUES(2,'admin','delete_person','1')"
        )
    _, visits = _history_visits(state, store, "door-kit", None, None, None)
    assert visits[0]["people"] == []
    assert comparable(visits) == comparable(fresh_visits(store)[1])


def test_history_cache_bypasses_time_windows_and_is_concurrent_safe(tmp_path):
    store = Store(tmp_path)
    seed(store)
    state = SimpleNamespace(history_cache={}, history_cache_lock=threading.Lock())
    add_event(store, "r1", 0, "DENIED", "unknown")
    add_event(store, "r2", 10_000, "DENIED", "unknown")

    count, visits = _history_visits(state, store, "door-kit", 5_000, 20_000, None)
    assert count == 1 and len(visits) == 1
    assert state.history_cache == {}

    errors = []

    def poll():
        try:
            for _ in range(20):
                _history_visits(state, store, "door-kit", None, None, None)
        except BaseException as exc:  # pragma: no cover - failure detail
            errors.append(exc)

    threads = [threading.Thread(target=poll) for _ in range(4)]
    for thread in threads:
        thread.start()
    for i in range(20):
        add_event(store, f"rx{i}", 20_000 + i * 10_000, "DENIED", "unknown")
    for thread in threads:
        thread.join(timeout=10)
    assert not errors
    assert all(not thread.is_alive() for thread in threads)

    count, visits = _history_visits(state, store, "door-kit", None, None, None)
    fresh_count, fresh = fresh_visits(store)
    assert count == fresh_count
    assert comparable(visits) == comparable(fresh)
