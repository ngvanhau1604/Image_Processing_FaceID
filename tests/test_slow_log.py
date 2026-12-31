from types import SimpleNamespace

from smartdoor.access import rate_limited_warning


def test_rate_limited_warning_suppresses_repeats():
    state = SimpleNamespace()
    assert rate_limited_warning(state, "x", "slow %s", 1, interval=60)
    assert not rate_limited_warning(state, "x", "slow %s", 2, interval=60)
    assert state.slow_log["x"][1] == 1
    assert rate_limited_warning(state, "y", "slow %s", 3, interval=60)
