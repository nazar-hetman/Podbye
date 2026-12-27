"""History says "Today" for today, not for the last 24 hours."""
import datetime

import pytest

from app.screens import history


@pytest.mark.parametrize("now, scanned, said", [
    ("2026-12-27 00:10", "2026-12-26 14:20", "Yesterday 14:20"),
    ("2026-12-27 00:10", "2026-12-27 00:01", "Today 00:01"),
    ("2026-12-27 23:59", "2026-12-27 00:00", "Today 00:00"),
    ("2026-12-27 00:10", "2026-12-25 23:50", "2d ago"),
    ("2026-12-27 23:00", "2026-12-26 00:05", "Yesterday 00:05"),
    ("2026-12-27 00:10", "2026-12-21 23:50", "6d ago"),
    ("2026-12-27 23:00", "2026-12-20 23:30", "2026-12-20"),
    ("2027-01-01 00:05", "2026-12-31 23:55", "Yesterday 23:55"),
    # The day the clocks change has 23 or 25 hours.
    ("2026-03-30 00:30", "2026-03-29 00:10", "Yesterday 00:10"),
    ("2026-10-26 00:10", "2026-10-25 00:20", "Yesterday 00:20"),
])
def test_the_day_is_the_calendar_day(monkeypatch, now, scanned, said):
    stamp = lambda text: datetime.datetime.fromisoformat(text).timestamp()
    monkeypatch.setattr(history.time, "time", lambda: stamp(now))
    assert history._format_when(stamp(scanned)) == said


def test_no_time_is_a_dash():
    assert history._format_when(0) == "—"
