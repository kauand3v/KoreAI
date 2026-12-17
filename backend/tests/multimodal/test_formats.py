"""Media formats are recognised by their content, one format per signature."""

import typing

import pytest

from app.multimodal import FORMATS, FORMATS_BY_NAME, Modality, detect_format, formats_for
from app.security.tenants import ModalityName
from tests.multimodal.samples import HEADS, sample, wav_bytes


@pytest.mark.parametrize("name", sorted(HEADS))
def test_each_format_is_detected_from_its_signature(name):
    fmt = detect_format(sample(name)[:16])
    assert fmt is not None and fmt.name == name


def test_every_registered_format_has_a_sample_and_no_sample_matches_two_formats():
    assert set(HEADS) == set(FORMATS_BY_NAME)
    for name in HEADS:
        matching = [fmt.name for fmt in FORMATS if fmt.matches(sample(name)[:16])]
        assert matching == [name]


def test_a_real_wav_file_is_recognised():
    assert detect_format(wav_bytes()[:16]).name == "wav"


@pytest.mark.parametrize(
    "head",
    [
        b"\x1a\x45\xdf\xa3\x00\x00",  # WebM / Matroska: not accepted on purpose
        b"\xff\xf1\x50\x80",  # AAC ADTS: MPEG sync with the reserved layer
        b"\xff\xeb\x90\x00",  # MPEG sync with the reserved version
        b"\xff\xfb\xf0\x00",  # MPEG sync with the invalid bitrate index
        b"\x00\x00\x00\x20ftypqt  ",  # QuickTime brand
        b"RIFF\x24\x00\x00\x00AVI ",
        b"hello world",
        b"",
    ],
)
def test_other_content_is_not_recognised(head):
    assert detect_format(head) is None


def test_mpeg_frame_sync_without_id3_is_mp3():
    assert detect_format(b"\xff\xfb\x90\x00" + bytes(12)).name == "mp3"


def test_formats_by_modality():
    assert [f.name for f in formats_for(Modality.AUDIO)] == ["mp3", "wav", "ogg", "flac", "m4a"]
    assert [f.name for f in formats_for(Modality.IMAGE)] == ["png", "jpeg", "gif", "webp"]
    assert [f.name for f in formats_for(Modality.DOCUMENT)] == ["pdf"]


def test_canonical_type_and_extension_come_first():
    mp3 = FORMATS_BY_NAME["mp3"]
    assert (mp3.mime_type, mp3.extension) == ("audio/mpeg", ".mp3")


def test_tenant_permissions_know_the_same_modalities():
    assert set(typing.get_args(ModalityName)) == {m.value for m in Modality}
