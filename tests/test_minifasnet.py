from types import SimpleNamespace

import numpy as np
import pytest

from ai_pipeline.minifasnet import MiniFASNetDetector, minifasnet_tensor


def test_crop_keeps_bgr_scale_dtype_and_never_changes_source():
    image = np.zeros((480, 640, 3), np.uint8)
    image[:] = (12, 105, 230)
    original = image.copy()
    for box in ((0, 0, 100, 120), (540, 360, 100, 120), (200, 150, 100, 120)):
        for scale in (2.7, 4.0):
            tensor = minifasnet_tensor(image, box, scale)
            assert tensor.shape == (1, 3, 80, 80) and tensor.dtype == np.float32
            np.testing.assert_array_equal(tensor[0, :, 20, 20], [12, 105, 230])
    np.testing.assert_array_equal(image, original)


@pytest.mark.parametrize("box", [(-1, 0, 80, 80), (0, 0, 0, 80), (20, 20, 90, 80)])
def test_invalid_crop_rejects(box):
    with pytest.raises(ValueError):
        minifasnet_tensor(np.zeros((100, 100, 3), np.uint8), box, 2.7)


def test_missing_or_unapproved_model_cannot_enforce(tmp_path):
    detector = MiniFASNetDetector(tmp_path)
    assert not detector.ready and not detector.can_enforce
    assert detector.evaluate(np.zeros((100, 100, 3), np.uint8), (0, 0, 80, 80), require_approved=True).status == "unavailable"


def fake_session(logits):
    return SimpleNamespace(run=lambda *_: [np.array([logits], np.float32)])


@pytest.mark.parametrize("second,expected", [([0, 8, 0], "live"), ([8, 0, 0], "uncertain"), ([0, 1, 0], "uncertain")])
def test_both_networks_must_agree_and_scores_are_softmax_not_raw_logits(tmp_path, second, expected):
    detector = MiniFASNetDetector(tmp_path, allow_pretrained=True)
    detector._sessions = [(fake_session([0, 8, 0]), "input", "output", 2.7),
                          (fake_session(second), "input", "output", 4.0)]
    result = detector.evaluate(np.zeros((100, 100, 3), np.uint8), (10, 10, 80, 80), require_approved=True)
    assert result.status == expected and 0 <= result.score <= 1
    detector.allow_pretrained = False
    assert detector.evaluate(np.zeros((100, 100, 3), np.uint8), (10, 10, 80, 80), require_approved=True).status == "unavailable"


def test_agreement_on_spoof_is_required(tmp_path):
    detector = MiniFASNetDetector(tmp_path)
    detector._sessions = [(fake_session([9, 0, 0]), "input", "output", 2.7),
                          (fake_session([0, 0, 8]), "input", "output", 4.0)]
    assert detector.evaluate(np.zeros((100, 100, 3), np.uint8), (10, 10, 80, 80)).status == "spoof"


def test_slow_task_does_not_block_or_transfer_to_replacement(monkeypatch):
    from concurrent.futures import Future
    from ai_pipeline.liveness import PassiveCheck
    from ai_pipeline.streaming import MultiFaceTracker, FaceObservation
    job = Future()
    monkeypatch.setattr("ai_pipeline.liveness.submit_check", lambda *_: job)
    check = PassiveCheck(0)
    assert check.observe(0, 3, None, None, None) == ("checking", 3000)
    assert check.observe(3, 3, None, None, None) == ("timeout", 0)
    job.set_result("spoof")
    assert check.observe(4, 3, None, None, None)[0] == "timeout"
    tracker = MultiFaceTracker()
    face = FaceObservation((10, 10, 90, 90), 1)
    first = tracker.update([face], frame_id=1, now=0)[0]
    tracker.update([], frame_id=2, now=1)
    second = tracker.update([face], frame_id=3, now=2)[0]
    assert first.evidence is not second.evidence and second.evidence.started == 2
