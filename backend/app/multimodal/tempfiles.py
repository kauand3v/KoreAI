"""Temporary media files with guaranteed cleanup.

Uploaded media is never stored in the database or kept after the request
that brought it. When a step needs the content as a file (to read its
duration, or to send it to a provider), it goes into a private workspace
under ``MEDIA_TMP_DIR``:

- each request gets its own directory (mode ``0700``, random name), and each
  file in it is created exclusively with mode ``0600`` and a random name;
- the directory is removed when the request ends, whatever the outcome:
  success, error, timeout or cancellation (the removal runs in ``finally``
  and does not await, so a second cancellation cannot skip it); a write
  still running in its thread when the request is cancelled is let finish,
  and the directory is removed as soon as it has;
- what a crashed process left behind is removed by a sweep, at startup,
  every ``max_age / 2`` seconds while the app runs (also when idle), and
  when a workspace is opened if a sweep is due: workspaces older than
  ``MEDIA_TMP_MAX_AGE_SECONDS`` that no request holds;
- at shutdown every workspace left under the root is removed.

Sweeps only ever remove the store's own entries (names starting with
``req-`` or ``ready-``); anything else under the root is left alone. A
sweep runs only on a root that was prepared and is still a private
directory: if the root has since been replaced (a link, a shared
directory) nothing is swept and the store prepares it again on next use,
which refuses it.

``MEDIA_TMP_DIR`` must be a directory of its own: not a symbolic link, and
not a shared directory such as ``/tmp`` itself (world-writable or sticky),
which is refused. It is kept private (``0700``). In the production Compose
stack ``/tmp`` is a ``tmpfs`` (memory), so the default root
``/tmp/koreai-media`` never reaches a disk or a backup.

If the root cannot be prepared at startup (a mount missing, no permission),
the store tries again when it is next used; until then opening a workspace
answers ``media_storage_unavailable`` (503) and the readiness check fails.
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

from .errors import MediaUnavailableError

logger = logging.getLogger(__name__)

_SUFFIX = re.compile(r"^\.[a-z0-9]{1,8}$")
_WORKSPACE_PREFIX = "req-"
_PROBE_PREFIX = "ready-"
#: The only entries a sweep may remove.
_OWN_PREFIXES = (_WORKSPACE_PREFIX, _PROBE_PREFIX)


class TempWorkspace:
    """One request's private directory. Valid only inside
    :meth:`TempMediaStore.workspace`."""

    def __init__(self, path: Path):
        self.path = path
        self._writes: set[asyncio.Future[Path]] = set()

    def pending_writes(self) -> list[asyncio.Future[Path]]:
        """Writes still running in their threads."""
        return [write for write in self._writes if not write.done()]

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
        ``suffix`` is a short extension such as ``.mp3``.

        The write runs in a thread, which a cancellation cannot stop: the
        caller is released at once, and the workspace waits for the thread
        before it removes its directory."""
        write = asyncio.ensure_future(asyncio.to_thread(self._write, data, suffix))
        self._writes.add(write)
        write.add_done_callback(self._writes.discard)
        write.add_done_callback(_consume)
        return await asyncio.shield(write)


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
        #: True once :meth:`prepare` has succeeded.
        self.prepared = False

    @property
    def active(self) -> int:
        """Workspaces open right now."""
        return len(self._active)

    def prepare(self) -> int:
        """Create the root if needed, check it, and sweep it. Returns how many
        stale entries were removed. Called at startup, and again on next use
        if it failed. Raises ``ValueError`` for a root that must not be used
        and ``OSError`` when the file system refuses."""
        if self.root.is_symlink():
            raise ValueError(f"MEDIA_TMP_DIR must not be a symbolic link: {self.root}")
        if self.root.exists() and not self.root.is_dir():
            raise ValueError(f"MEDIA_TMP_DIR is not a directory: {self.root}")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.root.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"MEDIA_TMP_DIR is not a directory: {self.root}")
        if info.st_mode & (stat.S_IWOTH | stat.S_ISVTX):
            raise ValueError(
                f"MEDIA_TMP_DIR must be a directory of its own, not a shared one "
                f"(world-writable or sticky, like /tmp): {self.root}"
            )
        if stat.S_IMODE(info.st_mode) & 0o077:
            # Keep the media of other requests private to this process's user.
            self.root.chmod(0o700)
        removed = self._sweep(self.max_age_seconds)
        self.prepared = True
        return removed

    def _root_is_private_dir(self) -> bool:
        try:
            info = self.root.lstat()
        except FileNotFoundError:
            return False
        return stat.S_ISDIR(info.st_mode) and not info.st_mode & (stat.S_IWOTH | stat.S_ISVTX)

    def check_writable(self) -> None:
        """Raise when a workspace cannot be created (readiness check)."""
        if not self.prepared:
            self.prepare()
        path = Path(tempfile.mkdtemp(prefix=_PROBE_PREFIX, dir=self.root))
        path.rmdir()

    def sweep(self, *, max_age_seconds: float | None = None) -> int:
        """Remove the store's own entries under the root that are older than
        the maximum age and that no open workspace holds.
        ``max_age_seconds=0`` removes all of them. Other entries are never
        touched, and nothing is swept unless the root was prepared and is
        still a private directory."""
        if not self.prepared:
            return 0
        if not self._root_is_private_dir():
            # Replaced or removed since it was prepared: prepare it again on
            # next use (which refuses a link or a shared directory).
            self.prepared = False
            logger.error("temporary media root changed since it was prepared; not swept")
            return 0
        return self._sweep(self.max_age_seconds if max_age_seconds is None else max_age_seconds)

    def _sweep(self, max_age: float) -> int:
        now = self._clock()
        self._last_sweep = now
        removed = 0
        try:
            entries = list(os.scandir(self.root))
        except FileNotFoundError:
            return 0
        for entry in entries:
            if not entry.name.startswith(_OWN_PREFIXES):
                continue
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

    def _open(self) -> Path:
        if not self.prepared:
            self.prepare()
        self._maybe_sweep()
        return Path(tempfile.mkdtemp(prefix=_WORKSPACE_PREFIX, dir=self.root))

    @asynccontextmanager
    async def workspace(self) -> AsyncIterator[TempWorkspace]:
        """A private directory for one request, removed when the block ends.
        Raises :class:`MediaUnavailableError` (``media_storage_unavailable``)
        when the storage cannot be used."""
        try:
            path = self._open()
        except (OSError, ValueError) as exc:
            logger.error("temporary media storage is unavailable error=%s: %s", _name(exc), exc)
            raise MediaUnavailableError(
                "temporary media storage is unavailable", code="media_storage_unavailable"
            ) from None
        self._active.add(path)
        workspace = TempWorkspace(path)
        try:
            yield workspace
        finally:
            self._active.discard(path)
            pending = workspace.pending_writes()
            if pending:
                # Cancelled during a write: remove the directory once the
                # last thread writing into it has finished.
                def remove_when_written(_: object) -> None:
                    if not workspace.pending_writes():
                        _remove_workspace(path)

                for write in pending:
                    write.add_done_callback(remove_when_written)
            else:
                _remove_workspace(path)

    def clear(self) -> int:
        """Remove every workspace under the root that no request holds
        (shutdown)."""
        return self.sweep(max_age_seconds=0)


def _name(exc: BaseException) -> str:
    return type(exc).__name__


def _consume(future: asyncio.Future[Path]) -> None:
    # Mark a failure as seen: when its caller was cancelled nobody else reads
    # it, and asyncio would log it with its message.
    if not future.cancelled():
        future.exception()


def _remove_workspace(path: Path) -> None:
    if not _remove(path):
        logger.error("temporary media workspace could not be removed")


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
