import asyncio
import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import sample

from autosign.browser import BrowserExecutor, owned
from autosign.executions import Job, Outcome
from autosign.runtime import CAPACITY

STATE = json.dumps({
    "storage_state": {"cookies": [{"domain": "unit.invalid", "path": "/", "name": "id",
                                   "value": "fake", "secure": True}],
                      "origins": [{"origin": "https://unit.invalid",
                                   "localStorage": [{"name": "local", "value": "old"}]}]},
    "sessionStorage": {"https://unit.invalid": {"session": "old"}},
})


def job(action, direct=True, timeout=5):
    plugin = replace(sample(), execute=action, force_direct=direct, timeout=timeout)
    return Job(plugin, "example", STATE, Mock())


class Pool(BrowserExecutor):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.started = AsyncMock()
        self.launches = []
        self.contexts = []

    async def start(self):
        return SimpleNamespace(stop=self.started)

    async def launch(self, proxy):
        self.launches.append(proxy)
        return SimpleNamespace(close=AsyncMock(), is_connected=lambda: True,
                               new_context=self.context)

    async def context(self, **options):
        page = SimpleNamespace(set_default_timeout=Mock(), add_init_script=AsyncMock(),
                               evaluate=AsyncMock(side_effect=ValueError))
        ctx = SimpleNamespace(close=AsyncMock(), new_page=AsyncMock(return_value=page))
        self.contexts.append(ctx)
        return ctx


def test_concurrent(cfg):
    async def scenario():
        pool = Pool(replace(cfg, browser_proxy="http://127.0.0.1:8999"))
        gate = asyncio.Event()

        async def action(ctx):
            if len(pool.contexts) == CAPACITY:
                gate.set()
            await gate.wait()
            return Outcome("success")

        tasks = [pool.execute(job(action, i % 2 == 0)) for i in range(CAPACITY)]
        results = await asyncio.gather(*tasks)
        assert results == [Outcome("success")] * 4
        assert len(pool.contexts) == 4 and len(pool.launches) == 2
        assert None in pool.launches and pool.proxy in pool.launches
        for context in pool.contexts:
            context.close.assert_awaited_once()
        owned = list(pool.browsers.values())
        await pool.close()
        for browser in owned:
            browser.close.assert_awaited_once()
        pool.started.assert_awaited_once()

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["cancel", "timeout", "error", "start", "invalid"])
def test_interruption(cfg, mode):
    async def scenario():
        ready = asyncio.Event()
        pool = Pool(cfg)

        async def action(site):
            ready.set()
            site.before_send()
            if mode == "error":
                raise ValueError("PRIVATE")
            await asyncio.Event().wait()

        if mode == "start":
            pool.launch = AsyncMock(side_effect=RuntimeError)
        item = job(action, timeout=1)
        if mode == "invalid":
            item = replace(item, state="invalid")
        task = asyncio.create_task(pool.execute(item))
        if mode == "cancel":
            await asyncio.wait_for(ready.wait(), 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        elif mode == "invalid":
            assert await task == Outcome("needs_action") and not pool.contexts
        elif mode == "start":
            assert await task == Outcome("failed", retryable=True) and not pool.contexts
            pool.started.assert_awaited_once()
        else:
            assert await task == Outcome("uncertain")
            item.before_send.assert_called_once()
        await pool.close()
        for context in pool.contexts:
            context.close.assert_awaited_once()

    asyncio.run(scenario())


class LocalBrowser(BrowserExecutor):
    def __init__(self, config, folder):
        super().__init__(config)
        self.folder = folder
        self.profiles = []

    async def launch(self, proxy):
        binary = Path(self.driver.chromium.executable_path)
        dll = binary.with_name("chrome.dll")
        bundled = await asyncio.to_thread(binary.is_file) and (
            binary.suffix != ".exe" or dll.is_file() and dll.stat().st_size)
        channel = "chromium" if bundled else "chrome"
        work = self.folder / ("proxy" if proxy else "direct")
        work.mkdir()
        context = await self.driver.chromium.launch_persistent_context(
            work/"profile", channel=channel, artifacts_dir=work/"artifacts", headless=True,
            proxy=proxy, args=["--disable-gpu-shader-disk-cache", "--disable-background-networking",
                               "--disable-component-update", "--no-first-run", "--incognito",
                               "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
            + ([] if proxy else ["--no-proxy-server"]))
        self.profiles.append(context)
        return context.browser


class Handler(BaseHTTPRequestHandler):
    def do_CONNECT(self):
        if self.path != f"127.0.0.1:{self.server.server_port}":
            self.send_error(403)
            return
        self.server.calls.append("CONNECT")
        self.send_response(200)
        self.end_headers()
        self.close_connection = False

    def do_GET(self):
        if self.path != "/api":
            self.send_error(403)
            return
        self.server.calls.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", "5")
        self.end_headers()
        self.wfile.write(b"LOCAL")

    def log_message(self, *args):
        pass


def test_real_browser(cfg, folder):
    async def scenario(server):
        endpoint = "http://127.0.0.1:" + str(server.server_port)
        pool = LocalBrowser(replace(cfg, browser_proxy=endpoint), folder)
        observed = []

        async def action(ctx):
            page = ctx.page

            async def intercept(route):
                if route.request.url == "https://unit.invalid/":
                    await route.fulfill(body="<html>offline</html>", content_type="text/html")
                elif route.request.url == endpoint + "/api":
                    await route.continue_()
                else:
                    await route.abort()

            await page.context.route("**/*", intercept)
            assert await ctx.goto("/") == 200
            observed.append(await page.evaluate(
                "[document.cookie,localStorage.local,sessionStorage.session]"))
            await page.evaluate("""() => {
                localStorage.local = 'new'; sessionStorage.session = 'new';
                document.cookie = 'id=rotated; Secure; path=/';
            }""")
            ctx.origin = endpoint
            assert await ctx.request("/api") == (200, "LOCAL")
            return Outcome("already_signed")

        try:
            for direct in (True, False):
                result = await pool.execute(job(action, direct, 30))
                assert result.status == "already_signed"
                state = json.loads(result.refreshed)
                assert state["sessionStorage"]["https://unit.invalid"]["session"] == "new"
                assert state["storage_state"]["cookies"][0]["value"] == "rotated"
                assert state["storage_state"]["origins"][0]["localStorage"][0]["value"] == "new"
            assert observed == [["id=fake", "old", "old"]] * 2
            assert pool.browsers[True] is not pool.browsers[False]
            assert server.calls == ["/api", "CONNECT", "/api"]
            print("Chromium", pool.browsers[True].version, "direct and proxy", server.calls)
        finally:
            await pool.close()
        assert all(not profile.browser.is_connected() for profile in pool.profiles)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.calls = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(scenario(server))
        finally:
            server.shutdown()
            thread.join(3)

def test_cancel_resource_allocation():
    async def scenario():
        ready = asyncio.Event()
        released = asyncio.Event()
        resource = SimpleNamespace(close=AsyncMock())

        async def allocate():
            ready.set()
            await released.wait()
            return resource

        task = asyncio.create_task(owned(allocate(), "close"))
        await ready.wait()
        task.cancel()
        released.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        resource.close.assert_awaited_once()

    asyncio.run(scenario())


def test_launch_options(cfg):
    async def scenario():
        pool = BrowserExecutor(replace(cfg, browser_proxy="http://alice:SECRET@127.0.0.1:8999"))
        launch = AsyncMock()
        pool.driver = SimpleNamespace(chromium=SimpleNamespace(
            executable_path="fake/chrome.exe", launch=launch))
        await pool.launch(pool.proxy)
        options = launch.await_args.kwargs
        assert "SECRET" not in str(options["args"]) and "SECRET" not in options["proxy"]["server"]
        assert options["proxy"]["password"] == "SECRET"
        assert not any(k.startswith("AUTOSIGN_") for k in options["env"])
        await pool.launch(None)
        options = launch.await_args.kwargs
        assert options["proxy"] is None and "--no-proxy-server" in options["args"]

    asyncio.run(scenario())
