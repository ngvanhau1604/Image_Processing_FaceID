from datetime import datetime, timedelta, timezone

import pytest

from backend.app.models import ClassSession
from backend.app.services.attendance import calculate_late_minutes


@pytest.mark.parametrize(("offset_us", "expected"), [
    (-1, 0), (0, 0), (1, 1), (1_000_000, 1), (60_000_000, 1), (60_000_001, 2),
])
def test_late_minutes_around_grace_boundary(offset_us, expected):
    start = datetime(2026, 12, 8, tzinfo=timezone.utc)
    session = ClassSession(expected_start_time=start, late_grace_minutes=5)
    recorded = start + timedelta(minutes=5, microseconds=offset_us)
    assert calculate_late_minutes(session, recorded) == expected
