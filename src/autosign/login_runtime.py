import asyncio
import shutil
import sys
from pathlib import Path

from . import login_capture, vnc_bridge
from .login_process import Desktop


class LoginRuntime:
    def __init__(self, factory):
        self.factory = factory
        self.desktops = {}
        self.closing = {}
        self.tasks = {}

    @classmethod
    def available(cls, config):
        if sys.platform != "linux" or not Path("/dev/shm").is_dir():
            return None
        server = shutil.which("Xtigervnc") or shutil.which("Xvnc")
        chrome = shutil.which("chromium") or shutil.which("google-chrome")
        if server and chrome:
            return cls(lambda plugin: Desktop(config, plugin, server, chrome))
        return None

    def alive(self, sid):
        desktop = self.desktops.get(sid)
        return bool(desktop and sid not in self.closing and desktop.alive())

    async def run(self, sid, operation):
        task = self.tasks[sid] = asyncio.create_task(operation)
        try:
            return await task
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            raise RuntimeError from None
        finally:
            self.tasks.pop(sid, None)

    async def start(self, sid, plugin):
        if sid in self.desktops:
            raise ValueError
        desktop = self.desktops[sid] = self.factory(plugin)
        await self.run(sid, desktop.start())
        if not self.alive(sid):
            raise RuntimeError

    async def capture(self, sid):
        if not self.alive(sid) or sid in self.tasks:
            raise RuntimeError
        return await self.run(sid, login_capture.capture(self.desktops[sid]))

    async def socket(self, sid, receive, send, ready, lost):
        desktop = self.desktops[sid]
        await vnc_bridge.bridge(desktop.port, receive, send, ready, lost,
                                lambda: self.alive(sid))

    async def release(self, sid):
        if sid not in self.desktops:
            return
        if sid not in self.closing:
            self.closing[sid] = asyncio.create_task(self._close(sid))
        await asyncio.shield(self.closing[sid])

    async def _close(self, sid):
        try:
            active = self.tasks.get(sid)
            if active:
                if not active.cancelling():
                    active.cancel()
                await asyncio.wait({active}, timeout=0.5)
                if not active.done():
                    raise RuntimeError("登录任务尚未退出")
            async with asyncio.timeout(4):
                await self.desktops[sid].close()
            del self.desktops[sid]
        finally:
            self.closing.pop(sid, None)
