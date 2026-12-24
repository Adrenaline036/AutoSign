import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import login_fixtures as fixtures
import pytest
from conftest import sample
from login_fixtures import Chrome, website

from autosign.login_capture import Verification, collect, snapshot, trusted
from autosign.login_runtime import LoginRuntime


def test_real_cdp_twice(folder):
    async def scenario(server, pin):
        visits = []

        async def verify(site):
            assert await site.goto("/verify") == 200
            visits.append(await site.body())
            if len(visits) == 2:
                await site.page.evaluate("localStorage.local='changed'")
                await asyncio.sleep(0.2)
            return len(visits) == 2

        plugin = replace(sample(), verify=verify)
        desktop = Chrome(plugin, folder, server, pin)
        manager = LoginRuntime(lambda p: desktop)
        try:
            await manager.start("a", plugin)
            assert server.paths.count("/login") == 1 and not visits
            first = await manager.capture("a")
            assert not first.verified and desktop.alive()
            data = json.loads(first.state)
            assert data["sessionStorage"]["https://unit.invalid"]["key"] == "first"
            assert data["storage_state"]["cookies"][0]["httpOnly"]
            second = await manager.capture("a")
            assert second.verified and desktop.alive()
            data = json.loads(second.state)
            assert data["sessionStorage"]["https://unit.invalid"]["key"] == "second"
            assert data["storage_state"]["origins"][0]["localStorage"][0]["value"] == "changed"
            assert visits == ["test", "test"] and server.paths.count("/login") == 1
            print("CDP twice, original page intact, HttpOnly + localStorage + sessionStorage OK")
        finally:
            await manager.release("a")
        assert desktop.proc.returncode is not None and not manager.desktops

    with website(folder) as (server, pin):
        asyncio.run(scenario(server, pin))


@pytest.mark.parametrize("url", ["http://unit.invalid/", "https://unit.invalid:442/",
                                 "https://fakeunit.invalid/", "https://guest@unit.invalid/"])
def test_untrusted(url):
    assert not trusted(sample(), SimpleNamespace(url=url))


def test_probe_read_only():
    probe = Verification(None, SimpleNamespace(plugin=sample(), before_send=Mock()))
    with pytest.raises(ValueError):
        asyncio.run(probe.request("/submit", submit=True))


def test_probe_failed():
    async def verify(site):
        raise TimeoutError

    original = Mock(url="https://unit.invalid/", is_closed=lambda: False,
                    bring_to_front=AsyncMock())
    original.evaluate = AsyncMock(return_value=("https://unit.invalid", {"key": "test"}))
    probe = Mock(close=AsyncMock())
    desktop = SimpleNamespace(plugin=replace(sample(), verify=verify))
    context = SimpleNamespace(pages=[original], new_page=AsyncMock(return_value=probe))
    context.storage_state = AsyncMock(return_value={"cookies": [], "origins": []})
    with pytest.raises(TimeoutError):
        asyncio.run(collect(desktop, context))
    probe.close.assert_awaited_once()
    original.bring_to_front.assert_awaited_once()
    original.close.assert_not_called()


@pytest.mark.parametrize("verified", [True, False])
def test_redirect(verified):
    from autosign.plugins import baidu_tieba
    from autosign.registry import validate

    plugin = validate(baidu_tieba)
    original = Mock(url="https://www.baidu.com/", is_closed=lambda: False,
                    bring_to_front=AsyncMock(), evaluate=AsyncMock())
    probe = Mock(close=AsyncMock())
    context = SimpleNamespace(pages=[original], new_page=AsyncMock(return_value=probe))

    def storage(domain, value):
        return dict(cookies=[dict(name="sample", domain=domain, value=value, httpOnly=True)],
                    origins=[dict(origin="https://www.baidu.com", localStorage=[])])

    async def verify(site):
        return verified

    desktop = SimpleNamespace(plugin=replace(plugin, verify=verify), alive=lambda: True)
    cookie = dict(domain=".tieba.baidu.com", name="STOKEN", value="demo", path="/", expires=-1)
    first = storage(".baidu.com", "before")
    first["cookies"].append(cookie)
    after = storage(".baidu.com", "after")
    after["cookies"].append(cookie)
    first["cookies"] += storage("unrelated.invalid", "discard")["cookies"]
    context.storage_state = AsyncMock(side_effect=[first, after])
    result = asyncio.run(collect(desktop, context))
    data = json.loads(result.state)
    assert result.verified is verified and data["sessionStorage"] == {}
    assert data["storage_state"]["origins"] == []
    assert data["storage_state"]["cookies"] == storage(
        ".baidu.com", "after" if verified else "before")["cookies"] + [cookie]
    original.evaluate.assert_not_called()
    original.bring_to_front.assert_awaited_once()
    probe.close.assert_awaited_once()

    context.storage_state = AsyncMock(return_value=storage("fakebaidu.com", "discard"))
    with pytest.raises(ValueError):
        asyncio.run(collect(desktop, context))
    context.new_page.assert_awaited_once()


def test_405_readiness():
    from autosign.executions import Job
    from autosign.plugins import yamibo
    from autosign.registry import validate

    plugin = validate(yamibo)
    page = Mock(url="https://bbs.yamibo.com/", goto=AsyncMock(return_value=Mock(status=405)))
    site = Verification(page, Job(plugin, "", "", Mock()))
    with pytest.raises(ValueError):
        asyncio.run(site.goto(yamibo.PAGE))
    site.pause = AsyncMock()
    site.body = AsyncMock(side_effect=["等待"]*9+["今日已打卡"])
    site.has = AsyncMock(side_effect=lambda selector: "logout" in selector)
    site.value = AsyncMock(return_value="")
    assert asyncio.run(yamibo.verify(site)) is True
    assert site.pause.await_count == 9 and not site.sent
    site.body = AsyncMock(return_value="等待")
    with pytest.raises(ValueError):
        asyncio.run(yamibo.verify(site))
    with pytest.raises(ValueError):
        asyncio.run(site.goto("/unrelated"))


@pytest.fixture
def passport():
    from autosign.plugins import baidu_tieba
    from autosign.registry import validate

    origin = "https://passport.baidu.com"
    page = Mock(url=origin+"/login", is_closed=lambda: False,
                evaluate=AsyncMock(return_value=[origin, {"": "ignored", "valid": "yes"}]))
    storage = dict(cookies=[dict(name="sample", domain=".baidu.com", value="offline")],
                   origins=[dict(origin=origin, localStorage=[dict(name="valid", value="yes")])])
    context = SimpleNamespace(storage_state=AsyncMock(return_value=storage))
    return validate(baidu_tieba), context, page


@pytest.mark.parametrize("kind", ["cookie", "local", "session"])
def test_empty_names(passport, kind):
    from autosign import browser_state

    plugin, context, page = passport
    storage = context.storage_state.return_value
    if kind == "cookie":
        storage["cookies"].append(dict(name="", domain=".baidu.com", value="ignored"))
    if kind == "local":
        storage["origins"][0]["localStorage"].append(dict(name="", value="ignored"))
    if kind != "session":
        raw = json.dumps(dict(storage_state=storage, sessionStorage={}))
        with pytest.raises(ValueError):
            browser_state.checked(plugin, raw)
    result = asyncio.run(snapshot(plugin, context, page))
    assert "ignored" not in result and browser_state.checked(plugin, result) == result
    data = json.loads(result)
    assert len(data["storage_state"]["cookies"]) == 1
    assert data["sessionStorage"] == {"https://passport.baidu.com": {"valid": "yes"}}
    assert data["storage_state"]["origins"][0]["localStorage"] == [dict(name="valid", value="yes")]


@pytest.mark.parametrize("cause", ["navigate", "denied", "other", "same-site"])
def test_session_fallback(passport, cause, caplog):
    from playwright.async_api import Error

    plugin, context, page = passport
    if cause in ("navigate", "denied"):
        msg = "Execution context was destroyed" if cause == "navigate" else "SecurityError"
        page.evaluate.side_effect = Error(msg+" private-content")
    else:
        def jump():
            page.url = "https://"+("www" if cause == "other" else "tieba")+".baidu.com/"
            return context.storage_state.return_value
        context.storage_state.side_effect = jump
    data = json.loads(asyncio.run(snapshot(plugin, context, page)))
    assert not data["sessionStorage"]
    assert data["storage_state"] == context.storage_state.return_value
    assert caplog.messages == ["LOGIN_SESSION_SKIPPED"]


@pytest.mark.parametrize("cause", ["closed", "cancel", "timeout", "context", "unknown"])
def test_capture_failure(passport, cause, caplog):
    from playwright.async_api import Error
    from playwright.async_api import TimeoutError as PlaywrightTimeout

    plugin, context, page = passport
    if cause == "context":
        context.storage_state.side_effect = Error("private-content")
    elif cause == "closed":
        page.is_closed = Mock(side_effect=[False, True])
    else:
        page.evaluate.side_effect = {"cancel": asyncio.CancelledError(),
                                     "timeout": PlaywrightTimeout("private-content"),
                                     "unknown": Error("private-content")}[cause]
    with pytest.raises((asyncio.CancelledError, Error, ValueError)):
        asyncio.run(snapshot(plugin, context, page))
    if cause != "context":
        context.storage_state.assert_not_awaited()
    else:
        assert caplog.messages == ["LOGIN_CONTEXT_FAILED"]
    assert "private-content" not in caplog.text


@pytest.mark.parametrize("cause", ["EMPTY", "TOO_LARGE", "MALFORMED"])
def test_state_codes(passport, cause, caplog):
    plugin, context, page = passport
    page.evaluate.return_value = [page.url.removesuffix("/login"), {"": "ignored"}]
    data = context.storage_state.return_value
    data["origins"] = []
    cookie = data["cookies"][0]
    if cause == "EMPTY":
        cookie["name"] = ""
    elif cause == "TOO_LARGE":
        cookie["value"] = "a"*4_000_001
    else:
        cookie.pop("name")
    with pytest.raises((ValueError, KeyError)):
        asyncio.run(snapshot(plugin, context, page))
    assert caplog.messages == ["LOGIN_STATE_"+cause]


@pytest.mark.parametrize("missing", ["before", "after"])
def test_snapshot_requires_site_session(passport, missing, caplog):
    from autosign.contracts import Problem

    plugin, context, original = passport
    original.bring_to_front = AsyncMock()
    context.pages = [original]
    context.new_page = AsyncMock(return_value=Mock(close=AsyncMock()))
    plugin = replace(plugin, verify=AsyncMock(return_value=True))
    valid = {"origins": [], "cookies": [
        dict(name="STOKEN", domain=".tieba.baidu.com", path="/", value="private-demo", expires=-1)
    ]}
    incomplete = context.storage_state.return_value
    context.storage_state.side_effect = ([incomplete] if missing == "before"
                                         else [valid, incomplete])
    with pytest.raises(Problem) as err:
        asyncio.run(collect(SimpleNamespace(plugin=plugin, alive=lambda: True), context))
    assert err.value.code == "LOGIN_INCOMPLETE"
    assert context.new_page.await_count == (missing == "after")
    assert "private-demo" not in caplog.text and "STOKEN" not in caplog.text


@pytest.mark.parametrize(("cached", "system", "selection"), [
    ("ready", "ready", False), ("sandbox", "ready", True), ("failed", "ready", None),
    ("sandbox", "sandbox", None), ("ready", "failed", None),
])
def test_comparison(monkeypatch, folder, cached, system, selection):
    launch = AsyncMock(side_effect=[cached, system])
    monkeypatch.setattr(fixtures, "probe", launch)
    check = fixtures.compare(folder, "cache", "chrome")
    if selection is None:
        with pytest.raises(RuntimeError, match="comparison failed"):
            asyncio.run(check)
    else:
        assert asyncio.run(check) is selection
    folders = [call.args[2] for call in launch.await_args_list]
    assert folders == [folder/"playwright", folder/"system"]


@pytest.mark.parametrize("value", ["", "relative", "private-missing"])
def test_bad_override(folder, monkeypatch, value):
    if value == "private-missing":
        value = str(folder/value)
    monkeypatch.setenv("CHROME_BIN", value)
    with pytest.raises(RuntimeError, match="executable unavailable") as err:
        asyncio.run(Chrome(sample(), folder, Mock(), "").start())
    assert "private" not in str(err.value)


@pytest.mark.parametrize(("exit_code", "text", "expected"), [
    (-6, b"FATAL: No usable sandbox!", "signal=6 port=False page=False reason=sandbox"),
    (1, b"Failed to move to new namespace", "exit=1 port=False page=False reason=namespace"),
    (0, b"unexpected exit", "exit=0 port=False page=False reason=unknown"),
    (127, b"error while loading shared libraries", "exit=127 port=False page=False reason=library"),
])
def test_browser_diagnostics(monkeypatch, folder, exit_code, text, expected):
    async def scenario():
        secret = b"https://private.invalid/secret"
        stderr = AsyncMock()
        stderr.read.side_effect = [secret*1000, text[:8], text[8:], secret, b""]
        process = SimpleNamespace(returncode=exit_code, stderr=stderr)
        spawn = AsyncMock(return_value=process)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        monkeypatch.setenv("CHROME_BIN", fixtures.sys.executable)
        monkeypatch.setattr(fixtures, "version", lambda exe: "149.0.0.1")
        server = SimpleNamespace(server_port=443, ready=fixtures.threading.Event())
        browser = Chrome(sample(), folder, server, "PRIVATE")
        with pytest.raises(fixtures.StartupError) as err:
            await browser.start()
        await browser.close()
        assert stderr.read.await_count == 5 and browser.reader.done()
        assert "configured 149.0.0.1 early-exit" in str(err.value) and expected in str(err.value)
        assert "private" not in str(err.value).lower() and str(folder) not in str(err.value)
        assert "--no-sandbox" not in spawn.call_args.args
        assert spawn.call_args.kwargs["stderr"] == asyncio.subprocess.PIPE

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel", [False, True])
def test_start_cleanup(folder, monkeypatch, cancel):
    async def scenario():
        process = Mock(returncode=None, wait=AsyncMock())
        process.stderr.read = AsyncMock(return_value=b"")
        process.terminate.side_effect = lambda: setattr(process, "returncode", 1)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
        monkeypatch.setenv("CHROME_BIN", fixtures.sys.executable)
        monkeypatch.setattr(fixtures, "version", lambda exe: "149.0.0.1")
        browser = Chrome(sample(), folder, Mock(server_port=443), "")
        if cancel:
            task = asyncio.create_task(browser.start())
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            timeout = asyncio.timeout
            monkeypatch.setattr(asyncio, "timeout", lambda seconds: timeout(0))
            with pytest.raises(fixtures.StartupError, match="timeout"):
                await browser.start()
        await browser.close()
        assert browser.reader.done()
        process.terminate.assert_called_once()
        process.wait.assert_awaited_once()

    asyncio.run(scenario())


@pytest.mark.parametrize(("detail", "expected"), [
    (b'operation="userns_create" pid=321', "denied"),
    (b'operation="userns_create" pid=3210', "unconfirmed"),
    (b'operation="userns_create" ppid=321', "unconfirmed"),
    (b'operation="open" pid=321', "unconfirmed"),
])
def test_restricted_audit_lookup(monkeypatch, detail, expected, capsys):
    response = SimpleNamespace(returncode=0, stdout=b'apparmor="DENIED" ' + detail + b' private')
    run = Mock(return_value=response)
    monkeypatch.setattr(fixtures.subprocess, "run", run)
    assert fixtures.namespace_denial(321, 100) == expected
    command, = run.call_args.args
    assert command[:2] == ["journalctl", "-k"] and "--since=@100" in command
    assert "--lines=1" in command and "pid=321" in command[-1]
    assert run.call_args.kwargs == {"capture_output": True, "timeout": 3}
    run.side_effect = PermissionError("private")
    assert fixtures.namespace_denial(321, 100) == "unavailable"
    assert capsys.readouterr() == ("", "")
