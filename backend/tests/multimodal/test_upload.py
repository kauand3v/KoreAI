"""Phase 7.1: multipart uploads are parsed in memory with hard limits; one
file, known text fields, nothing else."""

import asyncio

import pytest

from app.multimodal import MediaError, MediaTooLargeError, UnsupportedMediaTypeError
from app.multimodal.upload import FORM_OVERHEAD_BYTES, read_upload

BOUNDARY = "testboundary123"
CONTENT_TYPE = f"multipart/form-data; boundary={BOUNDARY}"


def part(name: str, value: bytes, *, filename: str | None = None, ctype: str | None = None):
    disposition = f'form-data; name="{name}"'
    if filename is not None:
        disposition += f'; filename="{filename}"'
    lines = [f"--{BOUNDARY}", f"Content-Disposition: {disposition}"]
    if ctype:
        lines.append(f"Content-Type: {ctype}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + value + b"\r\n"


def body(*parts: bytes) -> bytes:
    return b"".join(parts) + f"--{BOUNDARY}--\r\n".encode()


async def _chunks(data: bytes, size: int):
    for start in range(0, len(data), size):
        yield data[start : start + size]


def read(data: bytes, *, chunk: int = 7, content_type: str = CONTENT_TYPE, **kwargs):
    kwargs.setdefault("max_file_bytes", 1000)
    kwargs.setdefault("text_fields", ("language",))
    return asyncio.run(read_upload(_chunks(data, chunk), content_type=content_type, **kwargs))


def code_of(data: bytes, **kwargs) -> str:
    with pytest.raises(MediaError) as caught:
        read(data, **kwargs)
    return caught.value.code


def test_reads_the_file_and_text_fields_across_chunk_boundaries():
    audio = bytes(range(256)) * 3
    data = body(
        part("language", b"pt"),
        part("file", audio, filename="memo.mp3", ctype="audio/mpeg"),
    )
    for size in (1, 7, 64, len(data)):
        upload = read(data, chunk=size)
        assert upload.file.data == audio
        assert upload.file.filename == "memo.mp3"
        assert upload.file.content_type == "audio/mpeg"
        assert upload.fields == {"language": "pt"}


def test_text_fields_are_optional_and_the_type_header_too():
    upload = read(body(part("file", b"abc", filename="x.wav")))
    assert upload.fields == {}
    assert upload.file.content_type is None


def test_a_file_at_the_limit_passes_and_one_byte_more_does_not():
    assert read(body(part("file", b"a" * 1000, filename="a.wav"))).file.data == b"a" * 1000
    with pytest.raises(MediaTooLargeError):
        read(body(part("file", b"a" * 1001, filename="a.wav")))


def test_a_declared_length_over_the_limit_is_refused_before_reading():
    consumed = []

    async def chunks():
        consumed.append(True)
        yield b""

    with pytest.raises(MediaTooLargeError):
        asyncio.run(
            read_upload(
                chunks(),
                content_type=CONTENT_TYPE,
                max_file_bytes=1000,
                declared_length=str(1000 + FORM_OVERHEAD_BYTES + 1),
            )
        )
    assert consumed == []


def test_a_body_streaming_past_the_limit_is_cut_off():
    # No Content-Length (chunked): the total is counted as it arrives, even
    # where the parser ignores the bytes (after the closing boundary).
    served = []

    async def endless():
        yield body(part("file", b"abc", filename="x.wav"))
        while True:
            served.append(1)
            yield b"x" * 1024

    with pytest.raises(MediaTooLargeError):
        asyncio.run(read_upload(endless(), content_type=CONTENT_TYPE, max_file_bytes=1000))
    assert len(served) <= (1000 + FORM_OVERHEAD_BYTES) // 1024 + 2


@pytest.mark.parametrize(
    "content_type", [None, "application/json", "audio/mpeg", "multipart/mixed; boundary=a"]
)
def test_only_multipart_form_data_is_accepted(content_type):
    with pytest.raises(UnsupportedMediaTypeError):
        read(body(part("file", b"abc", filename="x.wav")), content_type=content_type)


@pytest.mark.parametrize(
    "content_type", ["multipart/form-data", f"multipart/form-data; boundary={'b' * 201}"]
)
def test_a_missing_or_overlong_boundary_is_malformed(content_type):
    assert code_of(b"", content_type=content_type) == "malformed_upload"


@pytest.mark.parametrize(
    "data",
    [
        body(part("language", b"pt")),  # no file
        body(part("file", b"a", filename="a.wav"), part("file", b"b", filename="b.wav")),
        body(part("file", b"a", filename="a.wav"), part("model", b"whisper-1")),
        body(
            part("file", b"a", filename="a.wav"), part("language", b"pt"), part("language", b"en")
        ),
        body(part("file", b"a", filename="a.wav"), part("language", b"pt", filename="l.txt")),
        body(part("file", b"a", filename="a.wav"), part("language", b"\xff\xfe")),
        body(part("file", b"a", filename="a.wav"), part("language", b"p" * 300)),
        part("file", b"a", filename="a.wav"),  # never closed
        b"--" + BOUNDARY.encode() + b"\r\nContent-Disposition: attachment\r\n\r\nx\r\n",
        b"--" + BOUNDARY.encode() + b"\r\nX-A: 1\r\nX-A: 2\r\n\r\nx\r\n--" + BOUNDARY.encode(),
        b"--"
        + BOUNDARY.encode()
        + b'\r\nContent-Disposition: form-data; name="file"\r\nX-Pad: '
        + b"p" * 5000
        + b"\r\n\r\nx\r\n",
        b"garbage without any boundary",
    ],
    ids=[
        "missing-file",
        "two-files",
        "unknown-field",
        "repeated-field",
        "text-field-as-file",
        "non-utf8-text",
        "overlong-text",
        "incomplete",
        "not-form-data",
        "repeated-header",
        "overlong-headers",
        "garbage",
    ],
)
def test_malformed_forms_are_refused(data):
    assert code_of(data) == "malformed_upload"


def test_an_epilogue_is_ignored_but_a_preamble_is_refused():
    data = body(part("file", b"abc", filename="x.wav"))
    assert read(data + b"epilogue").file.data == b"abc"
    assert code_of(b"preamble\r\n" + data) == "malformed_upload"
