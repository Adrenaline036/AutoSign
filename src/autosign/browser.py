"""每个任务拥有独立上下文，直连与代理分进程运行。"""

import asyncio
import json
import os
import shutil
import sys
from dataclasses import replace
from pathlib import Path

from . import browser_state
from .browser_routing import direct, domains, proxy_options
from .executions import Outcome


async def release(close):
    try:
        async with asyncio.timeout(2):
            await close()
        return True
    except Exception:
        return False


async def owned(create, closer):
    # 取消恰好发生在创建过程中时，取回已分配的句柄再关闭。
    pending = asyncio.ensure_future(create)
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        try:
            async with asyncio.timeout(2):
                resource = await pending
            await release(getattr(resource, closer))
        except Exception:
            pass
        raise


class Site:
    def __init__(self, page, job):
        self.page = page
        self.origin = "https://" + job.plugin.domain
        self._mark = job.before_send
        self.sent = False
        self.progress = ()

    def before_send(self):
        if not self.sent:
            self._mark()
            self.sent = True

    def url(self, path):
        if not path.startswith("/") or path.startswith("//") or "\\" in path:
            raise ValueError
        return self.origin + path

    async def goto(self, path):
        response = await self.page.goto(self.url(path), wait_until="domcontentloaded")
        if not self.page.url.startswith(self.origin + "/"):
            return 401
        return response.status if response else 0

    async def body(self):
        return await self.page.locator("body").inner_text(timeout=5000)

    async def has(self, selector):
        return bool(await self.page.locator(selector).count())

    async def value(self, selector):
        if await self.has(selector):
            return await self.page.locator(selector).first.input_value(timeout=2000)
        return ""

    async def pause(self, seconds):
        await asyncio.sleep(seconds)

    async def request(self, path, *, submit=False, form=None):
        if form is not None and not submit:
            raise ValueError
        url = self.url(path)
        if submit:
            self.before_send()
        response = await self.page.context.request.fetch(
            url, method="GET" if form is None else "POST", form=form,
            headers={"Referer": self.origin + "/", "X-Requested-With": "XMLHttpRequest"},
            timeout=15000, max_redirects=0, max_retries=0,
        )
        try:
            raw = await response.body()
            if len(raw) > 4_000_000:
                raise ValueError
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeError:
                text = raw.decode("gb18030")
            return response.status, text
        finally:
            await release(response.dispose)

    async def payload(self, path, **kwargs):
        status, text = await self.request(path, **kwargs)
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        return status, data if isinstance(data, dict) else {}, text


class BrowserExecutor:
    def __init__(self, config):
        self.proxy = proxy_options(config.browser_proxy)
        self.rules = domains(config.direct_domains)
        self.lock = asyncio.Lock()
        self.driver = None
        self.browsers = {}
        self.closed = False

    async def start(self):
        from playwright.async_api import async_playwright

        return await async_playwright().start()

    async def launch(self, proxy):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("AUTOSIGN_")
               and k.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")}
        options = {}
        if sys.platform == "linux":
            options.update(executable_path=shutil.which("chromium"), chromium_sandbox=True)
        channel = None
        if sys.platform == "win32":
            dll = Path(self.driver.chromium.executable_path).with_name("chrome.dll")
            if not dll.is_file() or not dll.stat().st_size:
                channel = "chrome"
        return await self.driver.chromium.launch(
            headless=True, proxy=proxy, env=env, channel=channel, **options,
            args=[] if proxy else ["--no-proxy-server"],
        )

    async def acquire(self, plugin):
        use_proxy = bool(self.proxy) and not direct(plugin, self.rules)
        async with self.lock:
            if self.closed:
                raise RuntimeError
            browser = self.browsers.get(use_proxy)
            if browser is None or not browser.is_connected():
                self.browsers.pop(use_proxy, None)
                if not self.driver:
                    self.driver = await owned(self.start(), "stop")
                try:
                    option = self.proxy if use_proxy else None
                    browser = await owned(self.launch(option), "close")
                except BaseException:
                    if not self.browsers:
                        await release(self.driver.stop)
                        self.driver = None
                    raise
                self.browsers[use_proxy] = browser
            return browser

    async def close(self):
        async with self.lock:
            self.closed = True
            await asyncio.gather(*(release(b.close) for b in self.browsers.values()))
            self.browsers.clear()
            if self.driver:
                await release(self.driver.stop)
                self.driver = None

    async def execute(self, job):
        try:
            state = browser_state.decode(job.plugin, job.state)
        except (ValueError, TypeError, AttributeError, KeyError):
            return Outcome("needs_action")
        context = site = result = None
        try:
            async with asyncio.timeout(job.plugin.timeout):
                browser = await self.acquire(job.plugin)
                context = await owned(browser.new_context(
                    storage_state=state["storage_state"], service_workers="block",
                    accept_downloads=False, locale="zh-CN",
                ), "close")
                page = await context.new_page()
                page.set_default_timeout(15000)
                await browser_state.restore(page, state["sessionStorage"])
                site = Site(page, job)
                result = await job.plugin.execute(site)
                if result.status in ("success", "already_signed"):
                    value = await browser_state.capture(job.plugin, page, state["sessionStorage"])
                    result = replace(result, refreshed=value)
                return result
        except Exception:
            if isinstance(result, Outcome):
                return result
            if site and site.sent:
                return Outcome("uncertain", forums=site.progress)
            return Outcome("failed", retryable=True)
        finally:
            if context is not None:
                await asyncio.shield(release(context.close))
