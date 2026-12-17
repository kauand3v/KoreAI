"""Temporary media files with guaranteed cleanup.

Uploaded media is never stored in the database or kept after the request
that brought it. When a step needs the content as a file (to read its
duration, or to send it to a provider), it goes into a private workspace
under ``MEDIA_TMP_DIR``:

- each request gets its own directory (mode ``0700``, random name), and each
  file in it is created exclusively with mode ``0600`` and a random name;
- the directory is removed when the request ends, whatever the outcome:
  success, error, timeout or cancellation (the removal runs in ``finally``
  and does not await, so a second cancellation cannot skip it);
- what a crashed process left behind is removed by a sweep, at startup and
  then at most every ``max_age / 2`` seconds when a workspace is opened:
  entries older than ``MEDIA_TMP_MAX_AGE_SECONDS`` that no request holds;
- at shutdown everything left under the root is removed.

In the production Compose stack ``/tmp`` is a ``tmpfs`` (memory), so the
default root ``/tmp/koreai-media`` never reaches a disk or a backup. The
root must not be a symbolic link and is kept private (``0700``).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

_SUFFIX = re.compile(r"^\.[a-z0-9]{1,8}$")
_WORKSPACE_PREFIX = "req-"


class TempWorkspace:
    """One request's private directory. Valid only inside
    :meth:`TempMediaStore.workspace`."""

    def __init__(self, path: Path):
        self.path = path

    def _write(self, data: bytes, suffix: str) -> Path:
        if not _SUFFIX.fullmatch(suffix):
            raise ValueError(f"invalid file suffix {suffix!r}")
        path = self.path / f"{secrets.token_hex(8)}{suffix}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(data)
        return path

    async def write(self, data: bytes, *, suffix: str) -> Path:
        """Write ``data`` to a new file in the workspace and return its path.
        ``suffix`` is a short extension such as ``.mp3``."""
        return await asyncio.to_thread(self._write, data, suffix)


class TempMediaStore:
    def __init__(
        self,
        root: str | Path,
        *,
        max_age_seconds: float = 900.0,
        clock: Callable[[], float] = time.time,
        on_sweep: Callable[[int], None] | None = None,
    ):
        root = Path(root)
        if not root.is_absolute():
            raise ValueError("MEDIA_TMP_DIR must be an absolute path")
        if max_age_seconds <= 0:
            raise ValueError("max_age_seconds must be positive")
        self.root = root
        self.max_age_seconds = max_age_seconds
        self._clock = clock
        #: Told how many stale entries a sweep removed (when it removed any).
        self.on_sweep = on_sweep
        self._active: set[Path] = set()
        self._last_sweep: float | None = None

    @property
    def active(self) -> int:
        """Workspaces open right now."""
        return len(self._active)

    def prepare(self) -> int:
        """Create the root if needed, check it, and sweep it. Returns how many
        stale entries were removed. Called at startup."""
        if self.root.is_symlink():
            raise ValueError(f"MEDIA_TMP_DIR must not be a symbolic link: {self.root}")
        if self.root.exists() and not self.root.is_dir():
            raise ValueError(f"MEDIA_TMP_DIR is not a directory: {self.root}")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.root.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"MEDIA_TMP_DIR is not a directory: {self.root}")
        if stat.S_IMODE(info.st_mode) & 0o077:
            # Keep the media of other requests private to this process's user.
            self.root.chmod(0o700)
        return self.sweep()

    def check_writable(self) -> None:
        """Raise when a workspace cannot be created (readiness check)."""
        path = Path(tempfile.mkdtemp(prefix="ready-", dir=self.root))
        path.rmdir()

    def sweep(self, *, max_age_seconds: float | None = None) -> int:
        """Remove entries under the root older than the maximum age that no
        open workspace holds. ``max_age_seconds=0`` removes all of them."""
        max_age = self.max_age_seconds if max_age_seconds is None else max_age_seconds
        now = self._clock()
        self._last_sweep = now
        removed = 0
        try:
            entries = list(os.scandir(self.root))
        except FileNotFoundError:
            return 0
        for entry in entries:
            path = Path(entry.path)
            if path in self._active:
                continue
            try:
                age = now - entry.stat(follow_symlinks=False).st_mtime
            except FileNotFoundError:
                continue
            if age < max_age:
                continue
            if _remove(path):
                removed += 1
        if removed:
            logger.warning("stale temporary media removed count=%d", removed)
            if self.on_sweep is not None:
                try:
                    self.on_sweep(removed)
                except Exception:
                    logger.exception("temporary media sweep callback failed")
        return removed

    def _maybe_sweep(self) -> None:
        if self._last_sweep is None or self._clock() - self._last_sweep >= self.max_age_seconds / 2:
            self.sweep()

    @asynccontextmanager
    async def workspace(self) -> AsyncIterator[TempWorkspace]:
        """A private directory for one request, removed when the block ends."""
        self._maybe_sweep()
        path = Path(tempfile.mkdtemp(prefix=_WORKSPACE_PREFIX, dir=self.root))
        self._active.add(path)
        try:
            yield TempWorkspace(path)
        finally:
            self._active.discard(path)
            if not _remove(path):
                logger.error("temporary media workspace could not be removed")

    def clear(self) -> int:
        """Remove everything under the root that no workspace holds (shutdown)."""
        return self.sweep(max_age_seconds=0)


def _remove(path: Path) -> bool:
    """Remove a file, link or directory tree without following links."""
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    except FileNotFoundError:
        return True
    except OSError:
        logger.exception("temporary media entry could not be removed")
        return False
    return True
