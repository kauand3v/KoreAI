"""Media errors: stable codes, HTTP statuses, and the response body."""

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.multimodal import (
    ConsentRequiredError,
    MediaBusyError,
    MediaError,
    MediaRejectedError,
    MediaTooLargeError,
    MediaUnavailableError,
    ModalityNotAllowedError,
    ProviderFailureError,
    ProviderMisconfiguredError,
    ProviderTimeoutError,
    UnsupportedMediaTypeError,
    install_error_handler,
)


@pytest.mark.parametrize(
    "error, status, code",
    [
        (MediaTooLargeError("x"), 413, "media_too_large"),
        (UnsupportedMediaTypeError("x"), 415, "unsupported_media_type"),
        (MediaRejectedError("x", code="duration_too_long"), 422, "duration_too_long"),
        (ModalityNotAllowedError("x"), 403, "modality_not_allowed"),
        (ConsentRequiredError("x", notice_version="abc"), 428, "consent_required"),
        (MediaBusyError("x"), 429, "too_many_media_requests"),
        (ProviderMisconfiguredError("x"), 502, "provider_misconfigured"),
        (ProviderFailureError("x"), 502, "provider_error"),
        (MediaUnavailableError("x"), 503, "media_unavailable"),
        (ProviderTimeoutError("x"), 504, "provider_timeout"),
    ],
)
def test_status_and_code(error, status, code):
    assert isinstance(error, MediaError)
    assert (error.status_code, error.code) == (status, code)
    assert error.body().model_dump() == {"detail": "x", "code": code}


def test_retry_after_is_whole_seconds_and_at_least_one():
    assert MediaUnavailableError("x", retry_after=2.1).headers() == {"Retry-After": "3"}
    assert MediaUnavailableError("x", retry_after=0).headers() == {"Retry-After": "1"}
    assert MediaUnavailableError("x").headers() == {}


def make_app() -> FastAPI:
    app = FastAPI()
    install_error_handler(app)

    @app.get("/busy")
    async def busy():
        raise MediaBusyError("too many media requests in progress", retry_after=1)

    @app.get("/large")
    async def large():
        raise MediaTooLargeError("the upload is larger than 10 bytes")

    @app.get("/plain")
    async def plain():
        raise HTTPException(404, "not found")

    return app


def test_handler_answers_with_detail_code_and_retry_after():
    with TestClient(make_app()) as client:
        busy = client.get("/busy")
        large = client.get("/large")
        plain = client.get("/plain")
    assert busy.status_code == 429
    assert busy.json() == {
        "detail": "too many media requests in progress",
        "code": "too_many_media_requests",
    }
    assert busy.headers["Retry-After"] == "1"
    assert large.status_code == 413 and large.json()["code"] == "media_too_large"
    assert "Retry-After" not in large.headers
    # Other errors keep the format every route already uses.
    assert plain.json() == {"detail": "not found"}
