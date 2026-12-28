import csv

import pytest

from smartdoor.collect_calibration import new_samples, latest_id, save_labels
from smartdoor.setup import provision
from smartdoor.storage import Store
from smartdoor.vision import PROFILE


def test_collection_only_new_single_face_calibration_events(tmp_path):
    store = Store(tmp_path)
    provision(store, "admin", "test-calibration-fixture")
    with store.transaction() as db:
        db.execute("""INSERT INTO events(device,boot,request,time,decision,reason,score,profile,face_count)
                      VALUES ('door-kit','b','old',1,'DENIED','calibration_required',.7,?,1)""", (PROFILE,))
    after = latest_id(store, "door-kit")
    with store.transaction() as db:
        base = """INSERT INTO events(device,boot,request,time,decision,reason,score,profile,face_count)
                  VALUES ('door-kit','b',?,2,'DENIED',?,?,?,?)"""
        db.executemany(base, [
            ("valid", "calibration_required", .7, PROFILE, 1),
            ("group", "calibration_required", .7, PROFILE, 2),
            ("none", "no_face", None, PROFILE, 0),
            ("unscored", "calibration_required", None, PROFILE, 1),
        ])
    assert [r["request"] for r in new_samples(store, "door-kit", after)] == ["valid"]


def test_append_labels_and_reject_duplicates(tmp_path):
    file = tmp_path / "labels.csv"
    a = {"request": "a", "expected_code": "P1", "session": "cal-1"}
    b = {"request": "b", "expected_code": "UNKNOWN", "session": "cal-2"}
    save_labels(file, [a])
    save_labels(file, [b])
    with file.open() as stream:
        assert list(csv.DictReader(stream)) == [a, b]
    with pytest.raises(ValueError):
        save_labels(file, [a])
