"""Temporary media: private workspaces, removed whatever happens, and swept."""

import asyncio
import os
import stat
import threading

import pytest

from app.multimodal import MediaUnavailableError, TempMediaStore, TempWorkspace


def mode(path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


class Clock:
    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_prepare_creates_a_private_root(media_root):
    store = TempMediaStore(media_root)
    assert store.prepare() == 0
    assert media_root.is_dir() and mode(media_root) == 0o700


def test_prepare_tightens_a_root_others_can_read(media_root):
    media_root.mkdir()
    os.chmod(media_root, 0o750)  # noqa: S103 - the insecure state under test
    TempMediaStore(media_root).prepare()
    assert mode(media_root) == 0o700


def test_prepare_refuses_a_symlink_or_a_file(tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(ValueError, match="symbolic link"):
        TempMediaStore(link).prepare()
    file = tmp_path / "file"
    file.write_text("x")
    with pytest.raises(ValueError, match="not a directory"):
        TempMediaStore(file).prepare()


@pytest.mark.parametrize("shared_mode", [0o1777, 0o777, 0o1700])
def test_prepare_refuses_a_shared_directory_and_leaves_it_as_it_was(media_root, shared_mode):
    media_root.mkdir()
    os.chmod(media_root, shared_mode)  # noqa: S103 - a shared directory like /tmp
    (media_root / "someone-else").write_text("keep")
    with pytest.raises(ValueError, match="directory of its own"):
        TempMediaStore(media_root).prepare()
    assert stat.S_IMODE(os.lstat(media_root).st_mode) == shared_mode
    assert (media_root / "someone-else").read_text() == "keep"


def test_storage_that_cannot_be_prepared_is_retried_on_next_use(tmp_path):
    mount = tmp_path / "mount"
    mount.write_text("not mounted yet")  # the root's parent is not a directory
    store = TempMediaStore(mount / "media")
    with pytest.raises(OSError):
        store.prepare()
    assert not store.prepared
    with pytest.raises(OSError):
        store.check_writable()

    async def use():
        async with store.workspace() as workspace:
            return workspace.path.parent

    with pytest.raises(MediaUnavailableError) as err:
        asyncio.run(use())
    assert (err.value.status_code, err.value.code) == (503, "media_storage_unavailable")

    mount.unlink()
    mount.mkdir()  # the mount appears
    store.check_writable()
    assert store.prepared and mode(mount / "media") == 0o700
    assert asyncio.run(use()) == mount / "media"


def test_root_must_be_absolute_and_max_age_positive():
    with pytest.raises(ValueError, match="absolute"):
        TempMediaStore("relative/dir")
    with pytest.raises(ValueError, match="positive"):
        TempMediaStore("/media-root", max_age_seconds=0)


def test_workspace_files_are_private_and_removed_after_use(media_root):
    store = TempMediaStore(media_root)
    store.prepare()

    async def scenario():
        async with store.workspace() as workspace:
            path = await workspace.write(b"audio", suffix=".mp3")
            assert path.read_bytes() == b"audio" and path.suffix == ".mp3"
            assert mode(workspace.path) == 0o700 and mode(path) == 0o600
            assert workspace.path.parent == media_root
            assert store.active == 1
            return workspace.path

    used = asyncio.run(scenario())
    assert not used.exists() and store.active == 0
    assert list(media_root.iterdir()) == []


def test_workspace_is_removed_after_an_error(media_root):
    store = TempMediaStore(media_root)
    store.prepare()
    seen = {}

    async def scenario():
        async with store.workspace() as workspace:
            seen["path"] = workspace.path
            await workspace.write(b"audio", suffix=".wav")
            raise RuntimeError("provider failed")

    with pytest.raises(RuntimeError):
        asyncio.run(scenario())
    assert not seen["path"].exists() and list(media_root.iterdir()) == []


def test_workspace_is_removed_when_the_request_is_cancelled(media_root):
    store = TempMediaStore(media_root)
    store.prepare()
    seen = {}

    async def request(started: asyncio.Event):
        async with store.workspace() as workspace:
            seen["path"] = workspace.path
            await workspace.write(b"audio", suffix=".ogg")
            started.set()
            await asyncio.sleep(3600)

    async def scenario():
        started = asyncio.Event()
        task = asyncio.create_task(request(started))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert not seen["path"].exists() and list(media_root.iterdir()) == []


def test_workspace_is_removed_on_timeout(media_root):
    store = TempMediaStore(media_root)
    store.prepare()

    async def scenario():
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.01):
                async with store.workspace() as workspace:
                    await workspace.write(b"audio", suffix=".flac")
                    await asyncio.sleep(3600)

    asyncio.run(scenario())
    assert list(media_root.iterdir()) == []


@pytest.mark.parametrize("suffix", ["", "mp3", "../x", ".mp3/x", ".MP3", ".toolongsuffix"])
def test_write_refuses_unsafe_suffixes(media_root, suffix):
    store = TempMediaStore(media_root)
    store.prepare()

    async def scenario():
        async with store.workspace() as workspace:
            await workspace.write(b"x", suffix=suffix)

    with pytest.raises(ValueError, match="suffix"):
        asyncio.run(scenario())
    assert list(media_root.iterdir()) == []


def test_sweep_removes_only_old_entries_and_reports_them(media_root):
    clock = Clock()
    swept = []
    store = TempMediaStore(media_root, max_age_seconds=900, clock=clock, on_sweep=swept.append)
    store.prepare()
    old_dir = media_root / "req-old"
    old_dir.mkdir()
    (old_dir / "a.mp3").write_bytes(b"x")
    old_probe = media_root / "ready-old"
    old_probe.mkdir()
    new_dir = media_root / "req-new"
    new_dir.mkdir()
    for path in (old_dir, old_probe):
        os.utime(path, (clock.now - 1000, clock.now - 1000))
    os.utime(new_dir, (clock.now - 10, clock.now - 10))
    assert store.sweep() == 2
    assert swept == [2]
    assert sorted(p.name for p in media_root.iterdir()) == ["req-new"]


def test_sweep_and_clear_never_touch_what_the_store_did_not_create(media_root):
    clock = Clock()
    store = TempMediaStore(media_root, clock=clock)
    store.prepare()
    (media_root / "notes.txt").write_text("keep")
    (media_root / "data").mkdir()
    (media_root / "data" / "db.sqlite").write_bytes(b"keep")
    (media_root / "xreq-1").mkdir()
    for name in ("notes.txt", "data", "xreq-1"):
        os.utime(media_root / name, (clock.now - 5000, clock.now - 5000))
    assert store.sweep() == 0
    assert store.clear() == 0
    assert sorted(p.name for p in media_root.iterdir()) == ["data", "notes.txt", "xreq-1"]
    assert (media_root / "data" / "db.sqlite").read_bytes() == b"keep"


def test_sweep_never_follows_links(media_root, tmp_path):
    clock = Clock()
    store = TempMediaStore(media_root, clock=clock)
    store.prepare()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    link = media_root / "req-link"
    link.symlink_to(outside)
    os.utime(link, (clock.now - 5000, clock.now - 5000), follow_symlinks=False)
    assert store.sweep() == 1
    assert not link.exists() and (outside / "keep.txt").read_text() == "keep"


def test_sweep_and_clear_leave_open_workspaces_alone(media_root):
    store = TempMediaStore(media_root)
    store.prepare()

    async def scenario():
        async with store.workspace() as workspace:
            (media_root / "req-leftover").write_bytes(b"x")
            assert store.clear() == 1
            assert workspace.path.exists()

    asyncio.run(scenario())
    assert list(media_root.iterdir()) == []


def test_prepare_sweeps_what_a_previous_process_left(media_root):
    clock = Clock()
    media_root.mkdir(mode=0o700)
    left = media_root / "req-crashed"
    left.mkdir()
    os.utime(left, (clock.now - 2000, clock.now - 2000))
    assert TempMediaStore(media_root, clock=clock).prepare() == 1


def test_workspaces_trigger_a_sweep_at_most_every_half_max_age(media_root):
    clock = Clock()
    swept = []
    store = TempMediaStore(media_root, max_age_seconds=100, clock=clock, on_sweep=swept.append)
    store.prepare()

    def leftover(name):
        path = media_root / name
        path.write_bytes(b"x")
        os.utime(path, (clock.now - 500, clock.now - 500))

    async def use():
        async with store.workspace():
            pass

    leftover("req-a")
    clock.now += 10
    asyncio.run(use())
    assert swept == []  # swept at prepare, less than 50 s ago
    clock.now += 50
    asyncio.run(use())
    assert swept == [1]


def test_a_failing_sweep_callback_does_not_break_the_sweep(media_root):
    clock = Clock()

    def broken(count):
        raise RuntimeError("audit down")

    store = TempMediaStore(media_root, clock=clock, on_sweep=broken)
    store.prepare()
    (media_root / "req-x").write_bytes(b"x")
    os.utime(media_root / "req-x", (clock.now - 5000, clock.now - 5000))
    assert store.sweep() == 1


def test_check_writable(media_root):
    store = TempMediaStore(media_root)
    store.prepare()
    store.check_writable()
    assert list(media_root.iterdir()) == []


def test_sweep_needs_a_prepared_root_that_is_still_private(media_root, tmp_path):
    clock = Clock()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    theirs = elsewhere / "req-theirs"
    theirs.mkdir()
    os.utime(theirs, (clock.now - 5000, clock.now - 5000))
    store = TempMediaStore(media_root, clock=clock)
    media_root.mkdir()
    (media_root / "req-old").mkdir()
    os.utime(media_root / "req-old", (clock.now - 5000, clock.now - 5000))
    assert store.sweep() == 0 and store.clear() == 0  # not prepared yet
    assert (media_root / "req-old").exists()

    store.prepare()
    media_root.rmdir()
    media_root.symlink_to(elsewhere)  # replaced after it was prepared
    assert store.clear() == 0
    assert theirs.exists() and not store.prepared

    async def use():
        async with store.workspace():
            pass

    with pytest.raises(MediaUnavailableError, match="unavailable"):
        asyncio.run(use())  # preparing again refuses the link
    assert theirs.exists()


def test_a_write_cancelled_in_its_thread_is_removed_once_it_finishes(media_root, monkeypatch):
    store = TempMediaStore(media_root)
    store.prepare()
    started, release = threading.Event(), threading.Event()
    original = TempWorkspace._write

    def slow_write(self, data, suffix):
        started.set()
        release.wait(5)
        return original(self, data, suffix)

    monkeypatch.setattr(TempWorkspace, "_write", slow_write)
    seen = {}

    async def request():
        async with store.workspace() as workspace:
            seen["path"] = workspace.path
            await workspace.write(b"secret audio", suffix=".wav")

    async def scenario():
        task = asyncio.create_task(request())
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert seen["path"].exists()  # the thread is still writing into it
        release.set()
        for _ in range(500):
            if not seen["path"].exists():
                break
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert not seen["path"].exists()
    assert list(media_root.iterdir()) == []
