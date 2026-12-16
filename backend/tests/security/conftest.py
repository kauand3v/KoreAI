from datetime import UTC, datetime, timedelta

import pytest

from app.core.db import SQLiteDatabase


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def db():
    database = SQLiteDatabase(":memory:")
    yield database
    database.close()
