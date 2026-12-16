import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.core.config import Settings
from app.main import create_app


@pytest.fixture
def settings() -> Settings:
    # Pin every field the tests assert on, and ignore any local .env file.
    return Settings(
        _env_file=None,
        environment="test",
        service_name="koreai-backend",
        app_version=__version__,
    )


@pytest.fixture
def client(settings: Settings) -> TestClient:
    with TestClient(create_app(settings)) as test_client:
        yield test_client
