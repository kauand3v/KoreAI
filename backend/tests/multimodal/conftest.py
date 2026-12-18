import pytest


@pytest.fixture
def media_root(tmp_path):
    return tmp_path / "media"
