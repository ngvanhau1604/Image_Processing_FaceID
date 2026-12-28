from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from smartdoor.roll import RESCUE, detect, project, rotate

FRAME = np.zeros((241, 330, 3), dtype=np.uint8)
ROW = np.float32(
    [110, 60, 100, 120, 130, 100, 190, 100, 160, 120, 135, 150, 185, 150, 0.96]
)


@pytest.mark.parametrize("angle", [15, -15, 30, -30, 45, -45, 90, -90, 180])
def test_round_trip_odd_rectangle(angle):
    view, inverse = rotate(FRAME, angle)
    direct = cv2.invertAffineTransform(inverse)
    row = ROW.copy()
    marks = ROW[4:14].reshape(1, 5, 2)
    row[4:14] = cv2.transform(marks, direct).ravel()
    h, w = view.shape[:2]
    row[:2] = ((w - 1) / 2 - 50, (h - 1) / 2 - 60)
    face = project(row, inverse, angle, FRAME.shape)
    np.testing.assert_allclose(face.row[4:14], ROW[4:14], atol=1e-4)
    np.testing.assert_allclose(
        face.row[:2] + face.row[2:4] / 2, [164.5, 120], atol=1e-4
    )
    assert face.side == 100
    if abs(angle) == 90:
        np.testing.assert_allclose(face.row[2:4], [120, 100], atol=1e-4)


def test_pass_budget_fast_path_and_enrollment():
    detector = SimpleNamespace(landmark_rows=lambda _: [ROW])
    assert detect(detector, FRAME, False)[1] == 1
    detector.landmark_rows = lambda _: []
    assert detect(detector, FRAME, False) == ([], 1 + len(RESCUE))
    other = ROW.copy()
    other[:14:2] += 90
    other[2] = ROW[2]
    # Second face appears only in a quarter-turn view.
    _, inverse = rotate(FRAME, 90)
    other[4:14] = cv2.transform(
        other[4:14].reshape(1, 5, 2), cv2.invertAffineTransform(inverse)
    ).ravel()
    other[:4] = [60, 29, 120, 100]
    views = iter([[ROW], [], [], [other]])
    detector.landmark_rows = lambda _: next(views)
    faces, passes = detect(detector, FRAME, True)
    assert passes == 4 and len(faces) == 2


def test_duplicate_views_keep_one_but_not_two_in_same_pass():
    _, inverse = rotate(FRAME, 90)
    row = ROW.copy()
    row[4:14] = cv2.transform(
        row[4:14].reshape(1, 5, 2), cv2.invertAffineTransform(inverse)
    ).ravel()
    row[:4] = [60, 119, 120, 100]
    for count in (1, 2):
        views = iter([[ROW], [], [], [row] * count, [], []])
        faces, _ = detect(
            SimpleNamespace(landmark_rows=lambda _: next(views)), FRAME, True
        )
        assert len(faces) == count


def test_cpu_roll_on_procedural_drawing():
    from smartdoor_drawings import drawing
    from smartdoor.storage import data_directory
    from smartdoor.vision import SFACE_FILENAME, Vision

    directory = data_directory() / "models"
    if not (directory / SFACE_FILENAME).exists():
        pytest.skip("Run python -m smartdoor.models for ONNX tests")
    vision = Vision(directory)
    frame = cv2.imdecode(np.frombuffer(drawing(0), np.uint8), cv2.IMREAD_COLOR)
    for angle in [0, 15, -15, 30, -30, 45, -45, 90, -90, 180]:
        image, _ = rotate(frame, angle)
        jpeg = cv2.imencode(".jpg", image)[1].tobytes()
        for enrollment in (False, True):
            obs = vision.observe(jpeg, enrolling=enrollment)
            assert obs.count == 1 and obs.vector, (angle, enrollment, obs.reason)
    pair = np.hstack([frame, np.pad(np.rot90(frame), ((20, 20), (0, 0), (0, 0)))])
    obs = vision.observe(cv2.imencode(".jpg", pair)[1].tobytes(), enrolling=True)
    assert obs.reason == "multiple_faces" and not obs.vector


def test_live_mixed_roll_rescans_and_idle_budget():
    from collections import defaultdict
    from smartdoor_drawings import drawing
    from smartdoor.storage import data_directory
    from smartdoor.vision import SFACE_FILENAME, Vision

    path = data_directory() / "models"
    if not (path / SFACE_FILENAME).exists():
        pytest.skip("Install models to check live stream")
    vision = Vision(path)
    empty = cv2.imencode(".jpg", FRAME)[1].tobytes()
    timing = defaultdict(list)
    for _ in range(6):
        assert vision.observe(empty, timing, stream="live").reason == "no_face"
    assert sum(timing["passes"]) < 6 * (1 + len(RESCUE))
    frame = cv2.imdecode(np.frombuffer(drawing(0), np.uint8), cv2.IMREAD_COLOR)
    pair = np.hstack([frame, np.pad(np.rot90(frame), ((20, 20), (0, 0), (0, 0)))])
    jpeg = cv2.imencode(".jpg", pair)[1].tobytes()
    for _ in range(3):
        obs = vision.observe(jpeg, stream="live")
        assert obs.count == 2 and all(probe.vector for probe in obs.probes)
    assert vision.observe(jpeg, stream="live", enrolling=True).reason == "multiple_faces"
    vision.observe(empty, timing, stream="live", thorough=True)
    assert timing["passes"][-1] == 6
