import pytest

from app.core.db import SQLiteDatabase


@pytest.fixture
def db(tmp_path):
    database = SQLiteDatabase(tmp_path / "data" / "koreai.db")
    yield database
    database.close()
