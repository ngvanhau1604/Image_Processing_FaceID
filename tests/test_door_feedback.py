import pytest

from smartdoor.access import Decision, FaceResult
from smartdoor.feedback import Feedback
from smartdoor.hardware import sound_pin


def test_debounce_denial_and_reset():
    f = Feedback("boot")

    def check(t, label):
        faces = [] if label == "no_face" else [FaceResult(label)]
        return f.frame(t, Decision("DENIED", label), faces)

    assert check(100, "small")[0] == "seen"
    assert check(800, "small")[0] == "retry"
    assert check(4700, "blurry")[0] == "none"
    assert check(4800, "edge")[0] == "retry"
    assert check(5100, "unknown")[0] == "none"
    assert check(6500, "unknown")[0] == "denied"
    assert check(9200, "unknown")[0] == "none"
    check(9300, "no_face")
    check(10900, "no_face")
    assert check(11000, "permission_denied")[0] == "seen"
    assert check(12500, "permission_denied")[0] == "denied"


def test_no_negative_sound_with_valid_person():
    f = Feedback("boot")
    faces = [FaceResult("permission_denied", 2), FaceResult("permitted", 1), FaceResult("unknown")]
    assert f.frame(100, Decision("DENIED", "confirm_face"), faces) == ("seen", 180)
    for i in range(1, 10):
        assert f.frame(100+i*600, Decision("DENIED", "pulse_active"), faces)[0] == "none"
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
    from scripts.preview_buzzer import visit_sequence, LABELS
    assert set(cues) == set(LABELS)
    assert "offline" not in cues  # connection loss never beeps; web notifies
    assert cues["seen"] == [(880, 120)]
    for name, hz in {"wait": [784, 988], "open": [784, 988, 1318], "closing": [1568]*2,
                     "denied": [392, 330], "retry": [660, 520]}.items():
        assert [f for f, _ in cues[name] if f] == hz
    assert [cues[f"tick{i}"][0][0] for i in range(5, 0, -1)] == [660, 740, 830, 930, 1040]
    assert cues["tick1"] == [(1040, 130)] and cues["open"][-1] == (1318, 450)
    assert list(visit_sequence(3)) == ["seen", "wait", "tick3", "tick2", "tick1", "open", "closing"]
    assert all(notes and sum(ms for _, ms in notes) <= 1200 for notes in cues.values())


def test_late_arrival_skips_elapsed_ticks():
    f = Feedback("test")
    faces = [FaceResult("permitted", 5)]

    def emit(ms):
        d = Decision("DENIED", "cooldown", waiting=frozenset([5]), remaining_ms=ms)
        return f.frame(10000-ms, d, faces)[0]

    assert [emit(ms) for ms in (2150, 1800, 1650, 950, 100)] == ["wait", "tick2", "none", "tick1", "none"]
    assert f.frame(10000, Decision("DENIED", "no_face"), [])[0] == "none"
    assert not f.waiting


def test_auto_enrollment_signals_are_not_denied_beeps():
    f = Feedback("boot")
    faces = [FaceResult("unknown")]
    assert f.frame(100, Decision("DENIED", "shadow_testing", 1), faces) == ("none", 350)
    assert f.frame(700, Decision("DENIED", "approved_blocked", 1), faces) == ("none", 350)
    assert f.frame(1300, Decision("DENIED", "auto_activated", 1), faces) == ("saved", 250)
    assert f.frame(1900, Decision("DENIED", "auto_activated_hold", 1), faces) == ("none", 350)
