import pytest

from smartdoor.access import Decision, FaceResult
from smartdoor.feedback import Feedback
from smartdoor.hardware import sound_pin


def test_debounce_denial_and_reset():
    f = Feedback("boot")

    def check(t, label):
        faces = [] if label == "no_face" else [FaceResult(label)]
        return f.frame(t, Decision("DENIED", label), faces)

    assert check(100, "small") == ("none", 325)
    assert check(2000, "small")[0] == "none"
    assert check(2100, "unknown")[0] == "none"
    assert check(3300, "unknown")[0] == "none"
    assert check(3700, "unknown")[0] == "retry"
    assert check(3800, "no_face") == ("none", 600)
    assert check(4100, "unknown")[0] == "none"
    assert check(6100, "unknown")[0] == "none"
    check(6200, "no_face")
    check(7800, "no_face")
    assert check(7900, "permission_denied")[0] == "none"
    assert check(9500, "permission_denied")[0] == "denied"


def test_no_negative_sound_with_valid_person():
    f = Feedback("boot")
    faces = [FaceResult("permission_denied", 2), FaceResult("permitted", 1), FaceResult("unknown")]
    assert f.frame(100, Decision("DENIED", "confirm_face"), faces) == ("seen", 180)
    for i in range(1, 10):
        assert f.frame(100+i*600, Decision("DENIED", "single_pulse"), faces)[0] == "none"
    assert f.frame(6100, Decision("GRANTED", "authorized"), faces)[0] == "none"


def test_enrollment_signals():
    f = Feedback("boot")
    session = {"expires": 10000}

    def check(t, label):
        return f.frame(t, Decision("DENIED", label), [], session)[0]

    assert check(100, "no_face") == "begin"
    assert check(300, "multiple_faces") == "none"
    assert check(1600, "multiple_faces") == "group"
    assert check(3000, "multiple_faces") == "none"
    assert check(3500, "sample_collected") == "sample"
    assert check(4000, "duplicate_sample") == "none"
    assert check(4100, "blurry") == "none"
    assert check(5000, "enrollment_complete") == "saved"
    assert check(6000, "sample_collected") == "begin_sample"
    assert f.frame(10100, Decision("DENIED", "no_face"), [])[0] == "timeout"
    assert f.frame(10400, Decision("DENIED", "no_face"), [])[0] == "none"


@pytest.mark.parametrize("pin", [None, True, -1, 0, 2, 5, 19, 20, 21, 35, 48])
def test_reserved_or_conflicting_buzzer_pin_rejected(pin):
    info = {"gpio": pin, "verified_pwm_driver": True, "source": "test"}
    with pytest.raises(ValueError):
        sound_pin({"buzzer": info}, [5], 21)


def test_buzzer_requires_confirmed_driver():
    info = {"gpio": 14, "source": "test"}
    with pytest.raises(ValueError):
        sound_pin({"buzzer": info}, [], 21)
    info["verified_pwm_driver"] = True
    assert sound_pin({"buzzer": info}, [], 21) == 14


def test_on_off_driver_requires_separate_verification():
    info = {"gpio": 14, "mode": "on_off", "source": "test", "verified_pwm_driver": True}
    with pytest.raises(ValueError):
        sound_pin({"buzzer": info}, [], 21)
    info["verified_on_off_driver"] = True
    assert sound_pin({"buzzer": info}, [], 21) == 14


def test_preview_matches_firmware_patterns():
    from scripts.preview_buzzer import patterns

    cues = patterns()
    assert len(cues) == 17
    assert [hz for hz, _ in cues["wait"] if hz] == [1000, 1000]
    assert cues["tick3"] == cues["tick2"]
    assert cues["tick1"][0][1] >= 2*cues["tick2"][0][1]
    assert 350 <= sum(ms for _, ms in cues["closing"]) < 600
    assert cues["closing"][0][0] > cues["closing"][-1][0]
    assert cues["tick1"][0][0] > cues["tick2"][0][0]
    assert cues["retry"] == [(600, 500)]
    assert cues["open"] == [(1600, 100), (0, 55), (2400, 150)]
    assert all(notes and sum(ms for _, ms in notes) <= 500 for notes in cues.values())


def test_late_arrival_skips_elapsed_ticks():
    f = Feedback("test")
    faces = [FaceResult("permitted", 5)]

    def emit(ms):
        d = Decision("DENIED", "cooldown", waiting=frozenset([5]), remaining_ms=ms)
        return f.frame(10000-ms, d, faces)[0]

    assert [emit(ms) for ms in (2150, 1800, 1650, 950, 100)] == ["wait", "tick2", "none", "tick1", "none"]
    assert f.frame(10000, Decision("DENIED", "no_face"), [])[0] == "none"
    assert not f.waiting
