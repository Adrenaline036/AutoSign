"""保存时才连入专属浏览器，验证使用另一页，保留用户原登录页。"""

import asyncio
import json
import logging
from urllib.parse import urlsplit

from . import browser_state
from .browser import Site, owned, release
from .contracts import Problem
from .executions import Job
from .login import Capture


def deny():
    raise ValueError


class Verification(Site):
    readiness_path = None

    async def goto(self, path):
        status = await super().goto(path)
        if status == 405 and path == self.readiness_path:
            return status
        if status in (0, 405, 429) or status >= 500:
            raise ValueError
        return status

    async def request(self, path, *, submit=False, form=None):
        if submit or form is not None:
            raise ValueError
        status, text = await super().request(path)
        if status >= 500 or status == 429:
            raise ValueError
        return status, text


def trusted(plugin, page):
    url = urlsplit(page.url)
    return (url.username is None and url.password is None and url.port in (None, 443)
            and url.scheme == "https" and url.hostname in (plugin.domain, *plugin.login_hosts))


async def session_values(plugin, page):
    from playwright.async_api import Error
    from playwright.async_api import TimeoutError as PlaywrightTimeout

    if not trusted(plugin, page):
        return {}
    origin = "https://" + urlsplit(page.url).hostname
    try:
        current = await browser_state.read_session(plugin, page)
    except PlaywrightTimeout:
        raise
    except Error as error:
        if page.is_closed() or not any(reason in str(error) for reason in (
                "Execution context was destroyed", "Cannot find context with specified id",
                "SecurityError", "Access is denied for this document")):
            raise
        logging.warning("LOGIN_SESSION_SKIPPED")
        return {}
    if current is None or current[0] != origin:
        logging.warning("LOGIN_SESSION_SKIPPED")
        return {}
    return {origin: current[1]}


async def snapshot(plugin, context, original):
    if original.is_closed():
        raise ValueError
    stage = "LOGIN_SESSION_READ_FAILED"
    try:
        sessions = await session_values(plugin, original)
        if original.is_closed():
            raise ValueError
        stage = "LOGIN_CONTEXT_FAILED"
        storage = await context.storage_state()
        if original.is_closed():
            raise ValueError
        if sessions and (not trusted(plugin, original)
                         or "https://" + urlsplit(original.url).hostname not in sessions):
            logging.warning("LOGIN_SESSION_SKIPPED")
            sessions = {}
        stage = "LOGIN_STATE_MALFORMED"
        state = browser_state.serialize(plugin, storage, sessions)
        return browser_state.checked(plugin, state)
    except browser_state.EmptyState:
        logging.warning("LOGIN_STATE_EMPTY")
        raise
    except browser_state.OversizedState:
        logging.warning("LOGIN_STATE_TOO_LARGE")
        raise
    except Exception:
        logging.warning(stage)
        raise


async def collect(desktop, context):
    plugin = desktop.plugin
    pages = [p for p in context.pages if not p.is_closed()]
    if not pages:
        raise ValueError
    original = next((p for p in reversed(pages) if trusted(plugin, p)), pages[-1])
    # 探测页可能下发匿名 Cookie，强存只能使用本次探测前已有的授权数据。
    before = await snapshot(plugin, context, original)
    check = getattr(plugin, "check_snapshot", None)
    if check:
        check(json.loads(before)["storage_state"])
    probe = await owned(context.new_page(), "close")
    try:
        site = Verification(probe, Job(plugin, "", "", deny))
        async with asyncio.timeout(15):
            verified = await plugin.verify(site)
        if type(verified) is not bool or not desktop.alive() or original.is_closed():
            raise ValueError
        state = await snapshot(plugin, context, original) if verified else before
        if not desktop.alive() or original.is_closed():
            raise ValueError
        if check:
            check(json.loads(state)["storage_state"])
        return Capture(state, verified)
    except Problem:
        raise
    except TimeoutError:
        logging.warning("LOGIN_VERIFY_TIMEOUT")
        raise
    except Exception:
        logging.warning("LOGIN_PROBE_FAILED")
        raise
    finally:
        if not await release(probe.close):
            raise RuntimeError
        if not original.is_closed():
            await original.bring_to_front()


async def capture(desktop):
    from playwright.async_api import async_playwright

    if not desktop.alive():
        raise RuntimeError
    driver = await owned(async_playwright().start(), "stop")
    try:
        if not desktop.alive():
            raise RuntimeError
        browser = await driver.chromium.connect_over_cdp(desktop.endpoint, timeout=3000)
        try:
            if len(browser.contexts) != 1:
                raise ValueError
            result = await collect(desktop, browser.contexts[0])
        finally:
            if not await release(browser.close):
                raise RuntimeError
    finally:
        if not await release(driver.stop):
            raise RuntimeError
    if not desktop.alive():
        raise RuntimeError
    return result
