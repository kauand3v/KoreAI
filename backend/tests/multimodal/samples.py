"""Samples for the multimodal tests: the leading bytes of each format, padded,
a real WAV file made with the standard library, and minimal files of the
other audio formats whose headers carry a duration."""

import io
import struct
import wave

PAD = b"\x00" * 64

HEADS = {
    "mp3": b"ID3\x04\x00\x00\x00\x00\x00\x00",
    "wav": b"RIFF\x24\x00\x00\x00WAVEfmt ",
    "ogg": b"OggS\x00\x02\x00\x00",
    "flac": b"fLaC\x00\x00\x00\x22",
    "m4a": b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00",
    "png": b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR",
    "jpeg": b"\xff\xd8\xff\xe0\x00\x10JFIF",
    "gif": b"GIF89a\x01\x00\x01\x00",
    "webp": b"RIFF\x24\x00\x00\x00WEBPVP8 ",
    "pdf": b"%PDF-1.7\n%\xe2\xe3",
}


def sample(name: str) -> bytes:
    return HEADS[name] + PAD


def wav_bytes(seconds: float = 1.0, rate: int = 8000) -> bytes:
    """A silent mono 16-bit WAV of ``seconds``."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"\x00\x00" * int(seconds * rate))
    return buffer.getvalue()


# Minimal files whose headers carry a duration (Phase 7.1: tinytag reads
# them). They hold no real audio.


def flac_bytes(seconds: float = 2.0, rate: int = 16000) -> bytes:
    """A FLAC stream with only its STREAMINFO block."""
    total = int(seconds * rate)
    # rate (20 bits), channels - 1 (3), bits per sample - 1 (5), total samples (36)
    bits = (rate << 44) | (0 << 41) | (15 << 36) | total
    info = struct.pack(">HH", 4096, 4096) + b"\x00" * 6 + bits.to_bytes(8, "big") + b"\x00" * 16
    return b"fLaC" + bytes([0x80]) + len(info).to_bytes(3, "big") + info


def _ogg_crc(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) if crc & 0x80000000 else (crc << 1)
            crc &= 0xFFFFFFFF
    return crc


def _ogg_page(packet: bytes, granule: int, sequence: int, flags: int) -> bytes:
    segments = [255] * (len(packet) // 255) + [len(packet) % 255]
    header = (
        b"OggS"
        + bytes([0, flags])
        + struct.pack("<qII", granule, 1234, sequence)
        + b"\x00\x00\x00\x00"
        + bytes([len(segments)])
        + bytes(segments)
    )
    page = header + packet
    return page[:22] + struct.pack("<I", _ogg_crc(page)) + page[26:]


def ogg_opus_bytes(seconds: float = 2.0) -> bytes:
    """An Ogg Opus stream: head, tags and one page whose granule gives the length."""
    head = b"OpusHead" + bytes([1, 1]) + struct.pack("<HIhB", 312, 48000, 0, 0)
    tags = b"OpusTags" + struct.pack("<I", 4) + b"test" + struct.pack("<I", 0)
    granule = 312 + int(seconds * 48000)
    return (
        _ogg_page(head, 0, 0, 2) + _ogg_page(tags, 0, 1, 0) + _ogg_page(b"\x00" * 10, granule, 2, 4)
    )


def mp3_bytes(seconds: float = 2.0) -> bytes:
    """Constant-bitrate MPEG-1 Layer III frames (128 kbps, 44.1 kHz, silent)."""
    frame = bytes([0xFF, 0xFB, 0x90, 0x00]) + b"\x00" * (417 - 4)
    return frame * (int(seconds * 44100 / 1152) + 1)


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def m4a_bytes(seconds: float = 2.0, timescale: int = 1000) -> bytes:
    """An MP4 audio file with only ``ftyp`` and ``moov/mvhd``."""
    ftyp = _box(b"ftyp", b"M4A " + struct.pack(">I", 0) + b"M4A mp42isom")
    mvhd = _box(
        b"mvhd",
        b"\x00\x00\x00\x00"
        + struct.pack(">IIII", 0, 0, timescale, int(seconds * timescale))
        + b"\x00" * 80,
    )
    return ftyp + _box(b"moov", mvhd)
