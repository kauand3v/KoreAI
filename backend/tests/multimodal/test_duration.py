"""Phase 7.1: durations come from the file's headers; anything unreadable is
``None`` (refused by the caller), never a guess."""

import asyncio
import logging

import pytest

from app.multimodal import MediaRejectedError, check_duration
from app.multimodal.duration import probe_duration, read_duration
from app.multimodal.formats import Modality
from app.multimodal.validation import MediaLimits

from .samples import flac_bytes, m4a_bytes, mp3_bytes, ogg_opus_bytes, wav_bytes

LIMITS = MediaLimits(
    modality=Modality.AUDIO,
    formats=frozenset({"wav", "mp3", "ogg", "flac", "m4a"}),
    max_bytes=1_000_000,
    min_seconds=0.5,
    max_seconds=3.0,
)


@pytest.mark.parametrize(
    ("suffix", "data", "seconds"),
    [
        (".wav", wav_bytes(1.0), 1.0),
        (".flac", flac_bytes(2.0), 2.0),
        (".ogg", ogg_opus_bytes(2.0), 2.0),
        (".mp3", mp3_bytes(2.0), 2.0),
        (".m4a", m4a_bytes(2.0), 2.0),
    ],
)
def test_reads_the_duration_of_each_format(tmp_path, suffix, data, seconds):
    path = tmp_path / f"audio{suffix}"
    path.write_bytes(data)
    assert read_duration(path) == pytest.approx(seconds, abs=0.05)


@pytest.mark.parametrize("suffix", [".wav", ".mp3", ".ogg", ".flac", ".m4a"])
def test_garbage_is_unreadable_not_guessed(tmp_path, suffix, caplog):
    path = tmp_path / f"audio{suffix}"
    secret = b"SECRET-CONTENT-" * 20
    path.write_bytes(secret)
    with caplog.at_level(logging.INFO, logger="app.multimodal.duration"):
        assert read_duration(path) is None
    # Neither the content nor the path is logged.
    assert "SECRET" not in caplog.text
    assert str(tmp_path) not in caplog.text


def test_a_zero_length_header_is_unreadable(tmp_path):
    path = tmp_path / "audio.wav"
    path.write_bytes(wav_bytes(0.0))
    assert read_duration(path) is None


def test_a_missing_file_raises(tmp_path):
    with pytest.raises(OSError):
        read_duration(tmp_path / "gone.wav")


def test_probe_runs_off_the_event_loop(tmp_path):
    path = tmp_path / "audio.wav"
    path.write_bytes(wav_bytes(1.0))
    assert asyncio.run(probe_duration(path)) == pytest.approx(1.0)


def test_unreadable_and_out_of_range_durations_are_refused(tmp_path):
    with pytest.raises(MediaRejectedError) as unreadable:
        check_duration(None, LIMITS)
    assert unreadable.value.code == "duration_unreadable"
    path = tmp_path / "long.flac"
    path.write_bytes(flac_bytes(10.0))
    with pytest.raises(MediaRejectedError) as too_long:
        check_duration(read_duration(path), LIMITS)
    assert too_long.value.code == "duration_too_long"
