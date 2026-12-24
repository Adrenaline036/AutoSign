"""每次登录独占一套 X 服务与浏览器进程，只管理本次启动的进程组。"""

import asyncio
import json
import logging
import os
import re
import secrets
import signal
import socket
import stat
import struct
import time
from contextlib import ExitStack
from pathlib import Path

from .browser_routing import direct, domains, proxy_options
from .database import regular


def route(config, plugin):
    if direct(plugin, domains(config.direct_domains)):
        return "--no-proxy-server"
    proxy = proxy_options(config.browser_proxy)
    if not proxy:
        return "--no-proxy-server"
    if "username" in proxy:
        raise ValueError
    return "--proxy-server=" + proxy["server"]


def xauthority(display):
    def field(value):
        return struct.pack(">H", len(value)) + value
    return (b"\xff\xff" + field(b"") + field(str(display).encode())
            + field(b"MIT-MAGIC-COOKIE-1") + field(secrets.token_bytes(16)))


def address(profile):
    marker = profile / "DevToolsActivePort"
    if not regular(marker) or marker.stat().st_size > 256:
        raise ValueError
    raw, path = marker.read_text(encoding="ascii").splitlines()
    if (not re.fullmatch("[1-9][0-9]{0,4}", raw) or int(raw) > 65535
            or not re.fullmatch("/devtools/browser/[0-9a-f-]{36}", path)):
        raise ValueError
    return int(raw), "ws://127.0.0.1:" + raw + path


def owns_listener(process, port):
    """Linux 下按监听套接字 inode 核实 PID，防止端口抢占。"""
    if process is None or process.returncode is not None:
        return False
    try:
        proc = Path("/proc") / str(process.pid)
        endpoint = f"0100007F:{port:04X}"
        rows = (proc / "net/tcp").read_text().splitlines()[1:]
        inodes = {f"socket:[{row[9]}]" for line in rows if (row := line.split())
                  and row[1] == endpoint and row[3] == "0A"}
        for fd in (proc / "fd").iterdir():
            try:
                if os.readlink(fd) in inodes:
                    return True
            except FileNotFoundError:
                continue
    except (OSError, IndexError):
        pass
    return False


async def spawn(args, env, owner, attr):
    pending = asyncio.create_task(asyncio.create_subprocess_exec(
        *args, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL, start_new_session=True))
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        setattr(owner, attr, await pending)
        raise


async def stop(process):
    if process is None:
        return
    # 组长先退出时只探测原组，避免向已复用的进程号发信号。
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            if process.returncode is None and os.getpgid(process.pid) == process.pid:
                os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
        for _ in range(15):
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                async with asyncio.timeout(1):
                    await process.wait()
                return
            await asyncio.sleep(0.05)
    raise RuntimeError("登录进程组未退出")


def mount_id(fd):
    for row in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
        if row.startswith("mnt_id:"):
            return int(row.split()[1])
    raise ValueError


def identity(info):
    return info.st_dev, info.st_ino, info.st_uid, info.st_mode


class SessionDirectory:
    """只保留本实例独占创建的目录句柄，关闭后不再按路径认领。"""

    def __init__(self, home):
        if home.parent != Path("/dev/shm") or not re.fullmatch("autosign-[0-9a-f]{32}", home.name):
            raise ValueError
        self.name = home.name
        self.flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
        with ExitStack() as stack:
            self.parent = os.open("/dev/shm", self.flags)
            stack.callback(os.close, self.parent)
            self.mount = mount_id(self.parent)
            os.mkdir(self.name, 0o700, dir_fd=self.parent)
            self.key = self.check_root()
            self.root = os.open(self.name, self.flags, dir_fd=self.parent)
            stack.callback(os.close, self.root)
            if identity(os.fstat(self.root)) != self.key or mount_id(self.root) != self.mount:
                raise ValueError
            self.handles = stack.pop_all()

    def check_root(self):
        info = os.stat(self.name, dir_fd=self.parent, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise ValueError
        return identity(info)

    async def clean(self):
        deadline = time.monotonic() + 1.5
        plan = []

        def check():
            if time.monotonic() >= deadline:
                raise TimeoutError
            if self.check_root() != self.key:
                raise ValueError

        async def collect(fd, chain):
            if len(chain) > 48:
                raise ValueError
            with os.scandir(fd) as entries:
                for item in entries:
                    if len(plan) % 64 == 0:
                        await asyncio.sleep(0)
                    check()
                    info = os.stat(item.name, dir_fd=fd, follow_symlinks=False)
                    key = identity(info)
                    if info.st_dev != self.key[0] or info.st_uid != self.key[2]:
                        raise ValueError
                    node = (fd, item.name, key)
                    if stat.S_ISDIR(info.st_mode):
                        child = os.open(item.name, self.flags, dir_fd=fd)
                        self.handles.callback(os.close, child)
                        if identity(os.fstat(child)) != key or mount_id(child) != self.mount:
                            raise ValueError
                        await collect(child, chain + (node,))
                    elif stat.S_IFMT(info.st_mode) not in (
                        stat.S_IFREG, stat.S_IFLNK, stat.S_IFSOCK, stat.S_IFIFO
                    ) or info.st_nlink != 1:
                        raise ValueError
                    if len(plan) >= 16384:
                        raise ValueError
                    plan.append((node, chain))

        with self.handles:
            check()
            await collect(self.root, ())
            for i, ((fd, name, key), chain) in enumerate(plan):
                if i % 32 == 0:
                    await asyncio.sleep(0)
                for parent, part, expected in chain + ((fd, name, key),):
                    info = os.stat(part, dir_fd=parent, follow_symlinks=False)
                    if identity(info) != expected:
                        raise ValueError
                check()
                remove = os.rmdir if stat.S_ISDIR(key[3]) else os.unlink
                remove(name, dir_fd=fd)
            check()
            os.rmdir(self.name, dir_fd=self.parent)


class Desktop:
    def __init__(self, config, plugin, xvnc, chrome):
        self.plugin = plugin
        self.proxy_flag = route(config, plugin)
        self.xvnc = xvnc
        self.chrome = chrome
        self.display = secrets.randbelow(20000) + 100
        self.home = Path("/dev/shm") / ("autosign-" + secrets.token_hex(16))
        self.profile = self.home / "profile"
        self.auth = self.home / "Xauthority"
        self.x = self.wm = self.browser = None
        self.port = self.debug = 0
        self.endpoint = None
        self.stopped = False
        self.directory = None

    def commands(self):
        server = [self.xvnc, f":{self.display}", "-auth", str(self.auth), "-nolisten", "tcp",
                  "-localhost", "-UseIPv6=0", "-interface", "127.0.0.1", "-rfbport",
                  str(self.port), "-SecurityTypes", "None", "-AcceptSetDesktopSize=1",
                  "-geometry", "1280x800", "-depth", "24", "-NeverShared=1",
                  "-DisconnectClients=0"]
        chrome = [self.chrome, "--user-data-dir=" + str(self.profile),
                  "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
                  "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
                  "--disable-component-update", "--disable-sync", "--disable-extensions",
                  "--disk-cache-size=1048576", "--disable-gpu-shader-disk-cache",
                  "--disable-breakpad", "--disable-crash-reporter", "--ozone-platform=x11",
                  "--window-position=0,0", "--window-size=1280,800", "--start-fullscreen",
                  self.proxy_flag, "--app=" + self.plugin.login_url]
        return server, chrome

    def alive(self):
        return (not self.stopped and self.wm is not None and self.wm.returncode is None
                and owns_listener(self.x, self.port)
                and owns_listener(self.browser, self.debug))

    async def start(self):
        if self.home.parent.resolve() != self.home.parent:
            raise ValueError
        if await asyncio.to_thread(Path(f"/tmp/.X11-unix/X{self.display}").exists):
            raise RuntimeError
        self.directory = SessionDirectory(self.home)
        self.profile.mkdir(mode=0o700)
        default = self.profile / "Default"
        default.mkdir(mode=0o700)
        fd = os.open(default / "Preferences", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf8") as stream:
            json.dump({"credentials_enable_service": False,
                       "profile": {"password_manager_enabled": False}}, stream)
        with self.auth.open("xb") as stream:
            stream.write(xauthority(self.display))
        env = {"DISPLAY": f":{self.display}", "XAUTHORITY": str(self.auth),
               "HOME": str(self.home), "TMPDIR": str(self.home), "LANG": "C.UTF-8",
               "XDG_RUNTIME_DIR": str(self.home), "PATH": "/usr/local/bin:/usr/bin:/bin"}
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        server, chrome = self.commands()
        self.x = await spawn(server, env, self, "x")
        while not owns_listener(self.x, self.port):
            if self.x.returncode is not None:
                raise RuntimeError
            await asyncio.sleep(0.08)
        wm = ["/usr/bin/matchbox-window-manager", "-use_titlebar", "no"]
        self.wm = await spawn(wm, env, self, "wm")
        self.browser = await spawn(chrome, env, self, "browser")
        while self.browser.returncode is None and self.x.returncode is None:
            try:
                self.debug, self.endpoint = address(self.profile)
                if self.alive():
                    return
            except (OSError, ValueError):
                pass
            await asyncio.sleep(0.08)
        raise RuntimeError

    async def close(self):
        self.stopped = True
        results = await asyncio.gather(stop(self.browser), stop(self.wm), stop(self.x),
                                       return_exceptions=True)
        if any(isinstance(r, BaseException) for r in results):
            raise RuntimeError("登录进程未完全退出")
        directory, self.directory = self.directory, None
        if directory:
            try:
                await directory.clean()
            except (OSError, ValueError, asyncio.CancelledError):
                logging.getLogger(__name__).error("登录临时目录清理未完成，已停止")
