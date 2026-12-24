import asyncio
import sys
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from conftest import sample, seed

from autosign.contracts import Problem
from autosign.login_process import Desktop, address, route, xauthority
from autosign.login_runtime import LoginRuntime

SERVER = """
import socket
with socket.socket() as s:
    s.bind(('127.0.0.1',0))
    s.listen()
    print(s.getsockname()[1], flush=True)
    with s.accept()[0] as conn:
        conn.sendall(b'RFB 003.008\\n')
        while data:=conn.recv(1024):
            conn.sendall(data)
"""


class Child:
    def __init__(self, plugin):
        self.proc = None
        self.closes = 0
        self.plugin = plugin

    async def start(self):
        self.proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-B", "-c", SERVER, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        self.port = int(await self.proc.stdout.readline())

    def alive(self):
        return self.proc is not None and self.proc.returncode is None

    async def close(self):
        self.closes += 1
        if self.alive():
            self.proc.terminate()
        if self.proc:
            await self.proc.wait()


def test_children(app):
    async def scenario():
        manager = LoginRuntime(Child)
        sessions = app.runtime.sessions
        sessions.manager = manager
        keys = [seed(app, str(k)) for k in ("甲", "乙", "丙")]

        async def connect(sid):
            events = asyncio.Queue()
            output = asyncio.Queue()
            events.put_nowait({"type": "websocket.connect"})
            task = asyncio.create_task(sessions.socket(sid, events.get, output.put))
            assert (await output.get())["type"] == "websocket.accept"
            assert (await output.get())["bytes"] == b"RFB 003.008\n"
            assert sessions.items[sid].connected
            events.put_nowait({"type": "websocket.receive", "bytes": b"offline"})
            assert (await output.get())["bytes"] == b"offline"
            return events, task

        try:
            plugins = app.runtime.plugins
            ids = [(await sessions.open(k, plugins))["id"] for k in keys[:2]]
            children = list(manager.desktops.values())
            assert children[0].port != children[1].port
            with pytest.raises(Problem) as error:
                await sessions.open(keys[2], plugins)
            assert error.value.code == "BUSY"
            async with asyncio.timeout(5):
                first, task = await connect(ids[0])
                second, other = await connect(ids[1])
                first.put_nowait({"type": "websocket.disconnect"})
                await task
                assert manager.alive(ids[1]) and not manager.alive(ids[0])
                await sessions.close(ids[1], {"save": False})
                await other
            assert all(c.closes == 1 and not c.alive() for c in children)
        finally:
            await sessions.expire(all_sessions=True)
        assert not manager.desktops

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel", [True, False])
def test_partial_start(app, cancel):
    async def scenario():
        sessions = app.runtime.sessions
        child = Child(sample())
        sessions.manager = LoginRuntime(lambda plugin: child)
        entered = asyncio.Event()
        start = child.start

        async def partial():
            await start()
            entered.set()
            if not cancel:
                raise RuntimeError
            await asyncio.Event().wait()

        child.start = partial
        task = asyncio.create_task(sessions.open(seed(app), app.runtime.plugins))
        await asyncio.wait_for(entered.wait(), 5)
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else Problem):
            await task
        assert not sessions.items and child.closes == 1 and not child.alive()

    asyncio.run(scenario())


def test_argv(cfg):
    proxy = replace(cfg, browser_proxy="http://127.0.0.1:8999")
    plugin = replace(sample(), force_direct=False)
    assert route(proxy, plugin) == "--proxy-server=http://127.0.0.1:8999"
    protected = replace(cfg, browser_proxy="http://name:PRIVATE@127.0.0.1:8999")
    with pytest.raises(ValueError):
        route(protected, plugin)
    assert route(protected, sample()) == "--no-proxy-server"
    assert route(replace(proxy, direct_domains="unit.invalid"), plugin) == "--no-proxy-server"
    a, b = [Desktop(proxy, plugin, "Xvnc", "chromium") for _ in range(2)]
    assert a.home != b.home and a.auth != b.auth
    assert xauthority(a.display) != xauthority(a.display)
    server, chrome = a.commands()
    assert "-localhost" in server and "-AcceptSetDesktopSize=1" in server
    assert server[server.index("-interface")+1] == "127.0.0.1"
    assert server[server.index("-nolisten")+1] == "tcp"
    assert "--remote-debugging-port=0" in chrome
    assert "--remote-debugging-address=127.0.0.1" in chrome
    assert "--no-sandbox" not in chrome and "--app="+plugin.login_url in chrome
    assert not any("allow-origins" in arg for arg in chrome)


@pytest.mark.parametrize("raw", ["0\n/path", "2345\nhttp://outside", "1234\n/devtools/browser/..",
                                 "99999\n/devtools/browser/"+"a"*36])
def test_marker(folder, raw):
    with (folder/"DevToolsActivePort").open("xb") as f:
        f.write(raw.encode())
    with pytest.raises(ValueError):
        address(folder)


def test_retry_release():
    async def scenario():
        child = Child(sample())
        child.close = AsyncMock(side_effect=[OSError(), None])
        manager = LoginRuntime(None)
        manager.desktops["test"] = child
        with pytest.raises(OSError):
            await manager.release("test")
        await asyncio.gather(manager.release("test"), manager.release("test"))
        assert not manager.desktops and child.close.await_count == 2

    asyncio.run(scenario())

def test_disconnect_cancels_capture_only(app, monkeypatch):
    async def scenario():
        from autosign import login_capture

        manager = LoginRuntime(Child)
        sessions = app.runtime.sessions
        sessions.manager = manager
        started = asyncio.Event()

        async def hold(desktop):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(login_capture, "capture", hold)
        sid = (await sessions.open(seed(app), app.runtime.plugins))["id"]
        item = sessions.items[sid]
        item.connected = True
        task = asyncio.create_task(sessions.close(sid, {"save": True}))
        await asyncio.wait_for(started.wait(), 2)
        sessions.lost(item)
        await sessions.release(sid)
        with pytest.raises(Problem):
            await task
        assert not task.cancelled()
        assert not manager.desktops and not manager.tasks
        assert not sessions.items and not item.allow_force

    asyncio.run(scenario())


def test_ws_from_application(app):
    from conftest import API, HEADERS, ORIGIN, add, post
    from starlette.testclient import TestClient

    manager = LoginRuntime(Child)
    app.runtime.sessions.manager = manager
    with TestClient(app, base_url=ORIGIN) as client:
        key = add(client)["id"]
        sid = post(client, f"/accounts/{key}/login-session")["id"]
        url = ORIGIN.replace("http:", "ws:") + API + f"/login-sessions/{sid}/vnc"
        with client.websocket_connect(url, headers=HEADERS) as ws:
            assert ws.receive_bytes() == b"RFB 003.008\n"
            ws.send_bytes(b"fragment")
            assert ws.receive_bytes() == b"fragment"
            ws.send_text("not binary")
            assert ws.receive()["type"] == "websocket.close"
    assert not manager.desktops
