"""Validation: size while reading, format by content, hints checked, duration."""

import asyncio
import math
import tracemalloc

import pytest

from app.multimodal import (
    MediaDescriptor,
    MediaLimits,
    MediaRejectedError,
    MediaTooLargeError,
    Modality,
    UnsupportedMediaTypeError,
    check_duration,
    identify,
    read_limited,
)
from tests.multimodal.samples import sample, wav_bytes

AUDIO = MediaLimits(
    modality=Modality.AUDIO,
    formats=frozenset({"mp3", "wav", "ogg", "flac", "m4a"}),
    max_bytes=1000,
    min_seconds=0.5,
    max_seconds=600,
)


def test_identify_describes_the_media_without_its_content():
    data = sample("mp3")
    described = identify(data, AUDIO, content_type="audio/mpeg", filename="note.mp3")
    assert described == MediaDescriptor(
        modality=Modality.AUDIO,
        format="mp3",
        mime_type="audio/mpeg",
        size_bytes=len(data),
        sha256=__import__("hashlib").sha256(data).hexdigest(),
    )
    assert set(MediaDescriptor.model_fields) == {
        "modality",
        "format",
        "mime_type",
        "size_bytes",
        "sha256",
        "duration_seconds",
    }


def test_empty_upload_is_rejected():
    with pytest.raises(MediaRejectedError) as err:
        identify(b"", AUDIO)
    assert (err.value.status_code, err.value.code) == (422, "media_empty")


def test_too_large_upload_is_rejected():
    with pytest.raises(MediaTooLargeError) as err:
        identify(sample("mp3") + bytes(1000), AUDIO)
    assert (err.value.status_code, err.value.code) == (413, "media_too_large")


def test_unknown_content_is_unsupported():
    with pytest.raises(UnsupportedMediaTypeError) as err:
        identify(b"not audio at all" * 4, AUDIO)
    assert (err.value.status_code, err.value.code) == (415, "unsupported_media_type")
    assert "accepted: flac, m4a, mp3, ogg, wav" in err.value.message


def test_a_recognised_format_of_another_modality_is_unsupported():
    with pytest.raises(UnsupportedMediaTypeError, match="png is not accepted here"):
        identify(sample("png"), AUDIO)


def test_a_format_outside_the_allowlist_is_unsupported():
    only_wav = MediaLimits(modality=Modality.AUDIO, formats=frozenset({"wav"}), max_bytes=1000)
    with pytest.raises(UnsupportedMediaTypeError, match="mp3 is not accepted"):
        identify(sample("mp3"), only_wav)


@pytest.mark.parametrize(
    "content_type", [None, "", "application/octet-stream", "AUDIO/MPEG", "audio/mpeg; x=1"]
)
def test_generic_or_matching_content_types_are_accepted(content_type):
    assert identify(sample("mp3"), AUDIO, content_type=content_type).format == "mp3"


def test_a_content_type_that_disagrees_with_the_content_is_refused():
    with pytest.raises(UnsupportedMediaTypeError, match="does not match the content"):
        identify(sample("mp3"), AUDIO, content_type="audio/wav")


@pytest.mark.parametrize("filename", ["a.mp3", "A.MP3", "C:\\Users\\x\\a.mp3", "noext", "dir/a."])
def test_matching_or_missing_extensions_are_accepted(filename):
    assert identify(sample("mp3"), AUDIO, filename=filename).format == "mp3"


def test_an_extension_that_disagrees_with_the_content_is_refused():
    with pytest.raises(UnsupportedMediaTypeError, match="extension '.wav'"):
        identify(sample("mp3"), AUDIO, filename="voice.wav")


def test_a_real_wav_file_is_identified():
    data = wav_bytes(0.05)
    assert identify(data, AUDIO, filename="x.wav").format == "wav"


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"formats": frozenset({"aac"})}, "unknown media formats"),
        ({"formats": frozenset({"png"})}, "are not audio formats"),
        ({"formats": frozenset()}, "at least one format"),
        ({"max_bytes": 0}, "max_bytes"),
        ({"min_seconds": 10, "max_seconds": 5}, "min_seconds"),
    ],
)
def test_limits_are_checked(kwargs, message):
    values = {"modality": Modality.AUDIO, "formats": frozenset({"mp3"}), "max_bytes": 10}
    with pytest.raises(ValueError, match=message):
        MediaLimits(**{**values, **kwargs})


async def _chunks(parts, seen):
    for part in parts:
        seen.append(part)
        yield part


def test_read_limited_refuses_a_declared_length_before_reading():
    seen = []
    with pytest.raises(MediaTooLargeError):
        asyncio.run(read_limited(_chunks([b"x"], seen), max_bytes=10, declared_length="11"))
    assert seen == []


def test_read_limited_stops_once_the_limit_is_passed():
    seen = []
    parts = [b"12345", b"67890", b"1", b"never read"]
    with pytest.raises(MediaTooLargeError):
        asyncio.run(read_limited(_chunks(parts, seen), max_bytes=10, declared_length="3"))
    assert seen == [b"12345", b"67890", b"1"]


def test_read_limited_returns_content_up_to_the_limit():
    data = asyncio.run(
        read_limited(_chunks([b"12345", b"67890"], []), max_bytes=10, declared_length="junk")
    )
    assert data == b"1234567890"


@pytest.mark.parametrize("seconds", [None, math.nan, math.inf, -1.0])
def test_unreadable_durations_are_refused(seconds):
    with pytest.raises(MediaRejectedError) as err:
        check_duration(seconds, AUDIO)
    assert err.value.code == "duration_unreadable"


def test_durations_outside_the_limits_are_refused():
    with pytest.raises(MediaRejectedError) as short:
        check_duration(0.2, AUDIO)
    with pytest.raises(MediaRejectedError) as long:
        check_duration(600.5, AUDIO)
    assert (short.value.code, long.value.code) == ("duration_too_short", "duration_too_long")


def test_durations_within_the_limits_are_returned():
    assert check_duration(0.5, AUDIO) == 0.5
    assert check_duration(600, AUDIO) == 600


def test_read_limited_does_not_copy_a_chunk_that_passes_the_limit():
    big = b"x" * 8_000_000  # allocated before measuring

    async def one_big_chunk():
        yield big

    tracemalloc.start()
    try:
        with pytest.raises(MediaTooLargeError):
            asyncio.run(read_limited(one_big_chunk(), max_bytes=1_000))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 1_000_000
