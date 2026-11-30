"""Tests for download scheduling helpers."""
from datetime import datetime, timedelta

import pytest

from mediagrab.schedule import is_due, parse_schedule


def test_parse_schedule_accepts_common_formats() -> None:
    assert parse_schedule("2026-12-01 09:30").year == 2026
    assert parse_schedule("2026-12-01T09:30:00+00:00").tzinfo is not None
    assert parse_schedule("  ") is None


def test_parse_schedule_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="date"):
        parse_schedule("tomorrow")


def test_is_due() -> None:
    assert is_due(None) is True
    assert is_due(str(datetime.now() - timedelta(days=1))) is True
    assert is_due(str(datetime.now() + timedelta(days=1))) is False
