"""Synthetic rows only. Never use these fixtures as hardware measurements."""

import json
import sys

import pytest

from smartdoor.evaluate import main, summarize
from smartdoor.setup import provision
from smartdoor.storage import Store


def trial(request="1", **changes):
    row = dict(
        request=request, scenario="authorized", session="test", condition="fixture",
        expected_code="A", recognized_code="A", result="GRANTED", pulse="yes",
        pulse_ms="2000", latency_ms="100", bolt_opened="yes", open_ms="1500",
        evidence_ref="fixture",
    )
    return row | changes


def test_grant_is_not_a_mechanical_open():
    report = summarize([
        trial(),
        trial("2", bolt_opened="no", open_ms=""),
        trial("3", recognized_code="B", open_ms="900"),
        trial("4", expected_code="B", recognized_code="", result="TIMEOUT",
              pulse="no", pulse_ms="", latency_ms="", bolt_opened="no", open_ms=""),
    ], bench=True)
    assert report["distinct_authorized_codes"] == 2
    assert report["by_scenario"]["authorized"]["correct_identity_grant_pct"] == 50
    bench = report["bench"]
    assert bench["correct_open_pct"] == 25
    assert bench["measured_correct_opens"] == 1
    assert bench["open_p95_ms"] == 1500 and report["latency_p95_ms"] == 100


def test_no_observation_is_not_a_closed_bolt():
    old = trial()
    for field in ("bolt_opened", "open_ms", "evidence_ref"):
        del old[field]
    assert "bench" not in summarize([old])
    bench = summarize([old, trial("2", open_ms="")], bench=True)["bench"]
    assert bench["correct_open_pct"] is None and bench["authorized_unobserved"] == 1
    assert bench["correct_opens"] == 1 and bench["open_p95_ms"] is None


def test_unexpected_open_even_when_server_times_out():
    rows = [
        trial(scenario="unknown", result="TIMEOUT", latency_ms="", expected_code="UNKNOWN"),
        trial("2", scenario="no_permission", bolt_opened="no", open_ms="", pulse="no", pulse_ms=""),
        trial("3", scenario="multiple", result="DENIED", bolt_opened="unobserved",
              open_ms="", pulse="unobserved", pulse_ms=""),
        trial("4", scenario="cycle"),
    ]
    bench = summarize(rows, bench=True)["bench"]
    assert bench["negative_trials"] == 3
    assert bench["negative_grants"] == bench["negative_pulses"] == bench["negative_opens"] == 1
    assert bench["negative_unobserved"] == 1 and bench["open_p95_ms"] is None


def test_opening_nearest_rank_and_no_simulated_observations():
    rows = [trial(str(i), open_ms=str(i * 100)) for i in range(1, 21)]
    bench = summarize(rows, bench=True)["bench"]
    assert bench["open_p50_ms"] == 1000 and bench["open_p95_ms"] == 1900
    with pytest.raises(ValueError, match="giả lập"):
        summarize(rows)


@pytest.mark.parametrize("change", [
    {"open_ms": "nan"}, {"open_ms": "0"}, {"open_ms": "-1"}, {"open_ms": "inf"},
    {"bolt_opened": "no"}, {"bolt_opened": "maybe"}, {"evidence_ref": " "},
    {"expected_code": "UNKNOWN"},
])
def test_invalid_observation(change):
    with pytest.raises(ValueError):
        summarize([trial(**change)], bench=True)


def test_cli_reports_bench_only_for_real_device(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SMARTDOOR_HOME", str(tmp_path))
    provision(Store(tmp_path), "test", "fixture-only")
    path = tmp_path / "trials.csv"
    row = trial()
    path.write_text(",".join(row) + "\n" + ",".join(row.values()) + "\n", encoding="utf-8-sig")
    args = ["evaluate", "report", str(path), "--evidence", "bench", "--camera", "OV3660",
            "--device", "door-kit"]
    monkeypatch.setattr(sys, "argv", args)
    main()
    assert json.loads(capsys.readouterr().out)["bench"]["correct_opens"] == 1
    args[-1] = "esp-demo"
    with pytest.raises(SystemExit):
        main()
    args[-1] = "webcam-demo"
    with pytest.raises(SystemExit):
        main()


def test_authentication_denominators_and_latency():
    rows = [trial(auth_ms="1350"), trial("2", result="DENIED", latency_ms="500"),
            trial("3", scenario="unknown", result="GRANTED", latency_ms="300"),
            trial("4", scenario="revoked", result="DENIED", latency_ms="200")]
    report = summarize(rows, bench=True)["authentication"]
    assert report == dict(success_pct=50, false_reject_pct=50, false_accept_pct=100,
                          measured_visits=1, visit_p50_ms=1350, visit_p95_ms=1350)
    assert summarize([trial()], bench=True)["authentication"]["false_accept_pct"] is None
