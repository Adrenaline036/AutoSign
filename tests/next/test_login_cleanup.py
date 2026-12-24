"""用纯内存描述符验证安全边界，宿主不创建或删除临时目录。"""

import asyncio
import signal
import stat
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import sample, seed

from autosign import login_process as lp
from autosign.login_runtime import LoginRuntime

HOME = Path("/dev/shm") / ("autosign-" + "3"*32)


def entry(ino, kind=stat.S_IFDIR):
    return SimpleNamespace(st_dev=9, st_ino=ino, st_uid=101, st_mode=kind | 0o700, st_nlink=1)


class Tree:
    O_RDONLY = 0
    O_DIRECTORY = 1
    O_NOFOLLOW = 2

    def __init__(self):
        self.nodes = {
            (1, HOME.name): entry(2),
            (2, "profile"): entry(3),
            (3, "db"): entry(4, stat.S_IFREG),
            (2, "SingletonLock"): entry(5, stat.S_IFLNK),
            (2, "socket"): entry(6, stat.S_IFSOCK),
            (2, "pipe"): entry(7, stat.S_IFIFO),
        }
        self.opened = set()
        self.removed = []
        self.mount = {1: 1, 2: 1, 3: 1}
        self.mkdir = Mock()
        self.getuid = lambda: 101

    def open(self, name, flags, dir_fd=None):
        assert flags == 3
        if dir_fd is None:
            assert name == "/dev/shm"
            fd = 1
        else:
            info = self.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            assert stat.S_ISDIR(info.st_mode)
            fd = info.st_ino
        self.opened.add(fd)
        return fd

    def close(self, fd):
        self.opened.remove(fd)

    def fstat(self, fd):
        return entry(fd)

    def stat(self, name, *, dir_fd, follow_symlinks):
        assert not follow_symlinks and dir_fd in self.opened
        return self.nodes[dir_fd, name]

    def scandir(self, fd):
        return nullcontext([SimpleNamespace(name=n) for parent, n in self.nodes if parent == fd])

    def unlink(self, name, *, dir_fd):
        assert dir_fd in self.opened
        self.removed.append((dir_fd, name))

    rmdir = unlink


@pytest.fixture
def tree(monkeypatch):
    fs = Tree()
    monkeypatch.setattr(lp, "os", fs)
    monkeypatch.setattr(lp, "mount_id", fs.mount.__getitem__)
    return fs


def test_owned_tree(tree):
    root = lp.SessionDirectory(HOME)
    tree.mkdir.assert_called_once_with(HOME.name, 0o700, dir_fd=1)
    asyncio.run(root.clean())
    assert set(tree.removed) == set(tree.nodes)
    assert tree.removed[-1] == (1, HOME.name)
    assert tree.removed.index((3, "db")) < tree.removed.index((2, "profile"))
    assert not tree.opened


@pytest.mark.parametrize("case", ["root", "user", "mode", "mount", "device", "link", "special"])
def test_preflight(tree, case):
    root = lp.SessionDirectory(HOME)
    if case == "root":
        tree.nodes[1, HOME.name] = entry(9)
    elif case == "user":
        tree.nodes[1, HOME.name].st_uid = 102
    elif case == "mode":
        tree.nodes[1, HOME.name].st_mode |= 0o010
    elif case == "mount":
        tree.mount[3] = 4
    elif case == "device":
        tree.nodes[2, "pipe"].st_dev = 10
    elif case == "link":
        tree.nodes[3, "db"].st_nlink = 2
    else:
        tree.nodes[2, "unknown"] = entry(21, stat.S_IFBLK)
    with pytest.raises(ValueError):
        asyncio.run(root.clean())
    assert not tree.opened and not tree.removed


def test_collision(tree):
    tree.mkdir.side_effect = FileExistsError
    with pytest.raises(FileExistsError):
        lp.SessionDirectory(HOME)
    for other in (HOME.parent, Path("/tmp")/HOME.name, HOME.parent/"autosign-old"):
        with pytest.raises(ValueError):
            lp.SessionDirectory(other)
    assert not tree.removed and not tree.opened


def test_swap(tree):
    root = lp.SessionDirectory(HOME)
    original = tree.stat

    def changed(name, **options):
        if name == "db" and tree.opened == {1, 2, 3}:
            tree.nodes[2, "profile"] = entry(8)
        return original(name, **options)

    tree.stat = changed
    with pytest.raises(ValueError):
        asyncio.run(root.clean())
    assert not tree.removed and not tree.opened


def test_cancel(tree):
    async def run():
        job = asyncio.create_task(lp.SessionDirectory(HOME).clean())
        await asyncio.sleep(0)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        await asyncio.sleep(0)
        assert not tree.removed and not tree.opened

    asyncio.run(run())


def desktop():
    return lp.Desktop(SimpleNamespace(browser_proxy=None, direct_domains=""),
                      sample(), "Xvnc", "chromium")


def test_no_background():
    async def run():
        manager = LoginRuntime(None)
        ready, done = asyncio.Event(), asyncio.Event()

        async def slow():
            try:
                ready.set()
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                await done.wait()

        child = desktop()
        cleanup = AsyncMock()
        child.directory = SimpleNamespace(clean=cleanup)
        manager.desktops["sid"] = child
        task = asyncio.create_task(manager.run("sid", slow()))
        await ready.wait()
        with pytest.raises(RuntimeError):
            await manager.release("sid")
        cleanup.assert_not_awaited()
        done.set()
        await task
        await asyncio.gather(*(manager.release("sid") for _ in range(4)))
        cleanup.assert_awaited_once()
        assert not manager.desktops and not manager.closing

    asyncio.run(run())


def test_dead_leader(monkeypatch):
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
    process = SimpleNamespace(pid=711, returncode=0, wait=AsyncMock())
    group = Mock(side_effect=[None, ProcessLookupError])
    monkeypatch.setattr(lp, "os", SimpleNamespace(killpg=group))
    asyncio.run(lp.stop(process))
    assert [c.args for c in group.call_args_list] == [(711, 0), (711, 0)]
    process.wait.assert_awaited_once()


def test_still_running(monkeypatch):
    async def run():
        child = desktop()
        child.browser = SimpleNamespace(pid=714, returncode=None)
        cleanup = AsyncMock()
        child.directory = SimpleNamespace(clean=cleanup)
        group = Mock()
        monkeypatch.setattr(lp, "os", SimpleNamespace(killpg=group, getpgid=lambda pid: pid))
        monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
        with pytest.raises(RuntimeError):
            await child.close()
        cleanup.assert_not_awaited()
        assert child.directory and group.called

    asyncio.run(run())


def test_cleanup_stop_releases_slot(app, caplog):
    async def run():
        sessions = app.runtime.sessions
        manager = LoginRuntime(None)
        sessions.manager = manager
        child = desktop()
        cleanup = AsyncMock(side_effect=PermissionError("PRIVATE_PATH"))
        child.directory = SimpleNamespace(clean=cleanup)
        manager.factory = lambda plugin: child
        child.start = AsyncMock()
        child.alive = lambda: not child.stopped
        key = seed(app)
        sid = (await sessions.open(key, app.runtime.plugins))["id"]
        await sessions.expire(all_sessions=True)
        assert sid not in sessions.items and not manager.desktops
        assert "PRIVATE_PATH" not in caplog.text and "清理未完成" in caplog.text
        cleanup.assert_awaited_once()

    asyncio.run(run())


def test_timeout_no_action(tree, monkeypatch):
    root = lp.SessionDirectory(HOME)
    clock = Mock(side_effect=[0, 2])
    monkeypatch.setattr(lp, "time", SimpleNamespace(monotonic=clock))
    with pytest.raises(TimeoutError):
        asyncio.run(root.clean())
    assert not tree.removed and not tree.opened


def test_partial_after_directory(app, tree):
    async def run():
        child = desktop()

        async def interrupted():
            child.directory = lp.SessionDirectory(HOME)
            raise RuntimeError

        child.start = interrupted
        manager = LoginRuntime(lambda plugin: child)
        sessions = app.runtime.sessions
        sessions.manager = manager
        from autosign.contracts import Problem
        with pytest.raises(Problem) as error:
            await sessions.open(seed(app), app.runtime.plugins)
        assert error.value.code == "UNAVAILABLE"
        assert tree.removed[-1] == (1, HOME.name)
        assert not sessions.items and not manager.desktops and not tree.opened

    asyncio.run(run())
