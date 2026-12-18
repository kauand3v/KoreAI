"""Reading the duration of an audio file (Phase 7.1).

The duration comes from the file's own headers, read by ``tinytag`` (MIT,
pure Python): WAV and FLAC headers, the last Ogg page, MP3 frames or their
Xing/VBRI header, the MP4 ``mvhd`` box. Nothing is decoded and nothing is
guessed: a file whose duration cannot be read gives ``None``, which the
caller refuses (``duration_unreadable``).
"""

from __future__ import annotations

import asyncio
import logging
import math
from pathlib import Path

from tinytag import TinyTag

logger = logging.getLogger(__name__)


def read_duration(path: Path) -> float | None:
    """The duration in seconds, or ``None`` when the headers do not say."""
    try:
        tag = TinyTag.get(path, tags=False, duration=True, image=False)
    except OSError:
        raise  # the file itself is missing or unreadable: not a property of the audio
    except Exception as exc:
        # Untrusted content: any parse failure means "unreadable". The type
        # is logged, never the content or the path.
        logger.info("audio duration unreadable error=%s", type(exc).__name__)
        return None
    duration = tag.duration
    if not isinstance(duration, int | float) or not math.isfinite(duration) or duration <= 0:
        return None
    return float(duration)


async def probe_duration(path: Path) -> float | None:
    """:func:`read_duration` in a thread (it reads the file)."""
    return await asyncio.to_thread(read_duration, path)
