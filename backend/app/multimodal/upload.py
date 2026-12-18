"""Reading a ``multipart/form-data`` upload with a size limit (Phase 7.1).

The body is parsed while it streams in, with ``python-multipart``'s
low-level parser: the file part is kept in memory up to ``max_file_bytes``
and refused (``413``) as soon as it passes the limit, so nothing is spooled
to the system's temporary directory and nothing larger than the limit is
ever held. A declared ``Content-Length`` above the limit (plus room for the
form's own framing) is refused before anything is read.

The form must hold exactly one file part, under ``file_field``, and may hold
the text fields listed in ``text_fields`` (each at most
``max_text_bytes``). Anything else (a second file, an unknown field, a
repeated field, a broken body) is refused with ``malformed_upload`` (422).
Only the file name's extension is ever used; the name is not stored, logged
or passed on.
"""

from __future__ import annotations

from collections.abc import AsyncIterable, Collection
from dataclasses import dataclass, field

from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header

from .errors import MediaRejectedError, MediaTooLargeError, UnsupportedMediaTypeError

#: Room for the boundaries, part headers and text fields around the file.
FORM_OVERHEAD_BYTES = 16_384
#: The most header bytes one part may carry.
MAX_PART_HEADER_BYTES = 4_096


@dataclass
class UploadedFile:
    data: bytes
    filename: str | None
    content_type: str | None


@dataclass
class Upload:
    file: UploadedFile
    fields: dict[str, str] = field(default_factory=dict)


def _malformed(message: str) -> MediaRejectedError:
    return MediaRejectedError(message, code="malformed_upload")


class _Part:
    def __init__(self) -> None:
        self.headers: dict[bytes, bytes] = {}
        self.name: str | None = None
        self.filename: str | None = None
        self.content_type: str | None = None
        self.is_file = False
        self.data = bytearray()
        self.header_bytes = 0


class _FormReader:
    def __init__(
        self,
        *,
        file_field: str,
        text_fields: Collection[str],
        max_file_bytes: int,
        max_text_bytes: int,
    ):
        self.file_field = file_field
        self.text_fields = frozenset(text_fields)
        self.max_file_bytes = max_file_bytes
        self.max_text_bytes = max_text_bytes
        self.file: UploadedFile | None = None
        self.fields: dict[str, str] = {}
        self.ended = False
        self._part = _Part()
        self._header_field = bytearray()
        self._header_value = bytearray()

    # python-multipart callbacks; an exception raised here stops the parser.

    def on_part_begin(self) -> None:
        self._part = _Part()

    def _count_header(self, size: int) -> None:
        self._part.header_bytes += size
        if self._part.header_bytes > MAX_PART_HEADER_BYTES:
            raise _malformed("a form part's headers are too long")

    def on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._count_header(end - start)
        self._header_field += data[start:end]

    def on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._count_header(end - start)
        self._header_value += data[start:end]

    def on_header_end(self) -> None:
        name = bytes(self._header_field).strip().lower()
        if name in self._part.headers:
            raise _malformed("a form part repeats a header")
        self._part.headers[name] = bytes(self._header_value).strip()
        self._header_field.clear()
        self._header_value.clear()

    def on_headers_finished(self) -> None:
        part = self._part
        disposition, options = parse_options_header(part.headers.get(b"content-disposition"))
        if disposition != b"form-data" or b"name" not in options:
            raise _malformed("a form part has no name")
        part.name = options[b"name"].decode("utf-8", "replace")
        if part.name == self.file_field:
            if self.file is not None:
                raise _malformed(f"send one file, as the {self.file_field!r} field")
            part.is_file = True
            raw_name = options.get(b"filename")
            part.filename = raw_name.decode("utf-8", "replace") if raw_name else None
            content_type, _ = parse_options_header(part.headers.get(b"content-type"))
            part.content_type = content_type.decode("latin-1") or None
        elif part.name in self.text_fields:
            if part.name in self.fields:
                raise _malformed(f"the {part.name!r} field is repeated")
            if b"filename" in options:
                raise _malformed(f"the {part.name!r} field must be text, not a file")
        else:
            raise _malformed(f"unexpected form field {part.name[:40]!r}")

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        part = self._part
        size = len(part.data) + (end - start)
        if part.is_file and size > self.max_file_bytes:
            raise MediaTooLargeError(f"the upload is larger than {self.max_file_bytes} bytes")
        if not part.is_file and size > self.max_text_bytes:
            raise _malformed(f"the {part.name!r} field is too long")
        part.data += data[start:end]

    def on_part_end(self) -> None:
        part = self._part
        if part.name is None:
            raise _malformed("a form part has no headers")
        if part.is_file:
            self.file = UploadedFile(
                data=bytes(part.data), filename=part.filename, content_type=part.content_type
            )
            return
        try:
            self.fields[part.name] = part.data.decode("utf-8")
        except UnicodeDecodeError:
            raise _malformed(f"the {part.name!r} field is not UTF-8 text") from None

    def on_end(self) -> None:
        self.ended = True


async def read_upload(
    chunks: AsyncIterable[bytes],
    *,
    content_type: str | None,
    max_file_bytes: int,
    declared_length: str | int | None = None,
    file_field: str = "file",
    text_fields: Collection[str] = (),
    max_text_bytes: int = 256,
) -> Upload:
    """Read a ``multipart/form-data`` body holding one file (see the module
    docstring for what is refused)."""
    media_type, options = parse_options_header(content_type)
    if media_type != b"multipart/form-data":
        raise UnsupportedMediaTypeError(
            f"send the upload as multipart/form-data, with the file in the {file_field!r} field"
        )
    boundary = options.get(b"boundary")
    if not boundary or len(boundary) > 200:
        raise _malformed("the multipart boundary is missing or too long")
    max_total = max_file_bytes + FORM_OVERHEAD_BYTES
    if declared_length is not None:
        text = str(declared_length).strip()
        if text.isdigit() and int(text) > max_total:
            raise MediaTooLargeError(f"the upload is larger than {max_file_bytes} bytes")
    reader = _FormReader(
        file_field=file_field,
        text_fields=text_fields,
        max_file_bytes=max_file_bytes,
        max_text_bytes=max_text_bytes,
    )
    parser = MultipartParser(
        boundary,
        {
            "on_part_begin": reader.on_part_begin,
            "on_header_field": reader.on_header_field,
            "on_header_value": reader.on_header_value,
            "on_header_end": reader.on_header_end,
            "on_headers_finished": reader.on_headers_finished,
            "on_part_data": reader.on_part_data,
            "on_part_end": reader.on_part_end,
            "on_end": reader.on_end,
        },
    )
    received = 0
    try:
        async for chunk in chunks:
            received += len(chunk)
            if received > max_total:
                raise MediaTooLargeError(f"the upload is larger than {max_file_bytes} bytes")
            parser.write(chunk)
        parser.finalize()
    except MultipartParseError:
        raise _malformed("the multipart body cannot be read") from None
    if not reader.ended:
        raise _malformed("the multipart body is incomplete")
    if reader.file is None:
        raise _malformed(f"the {file_field!r} file field is missing")
    return Upload(file=reader.file, fields=reader.fields)
