import asyncio
import json
from dataclasses import replace

import pytest
from conftest import sample, seed

from autosign import browser_state, executions
from autosign.browser_routing import direct, domains, proxy_options
from autosign.config import StartupError


def test_origin_boundary():
    plugin = replace(sample(), domain="a.unit.invalid", login_hosts=("id.unit.invalid",))
    hosts = [".unit.invalid", "a.unit.invalid", "id.unit.invalid", "wrongunit.invalid",
             ".invalid", "a.unit.invalid.evil"]
    origins = ["https://" + host for host in hosts] + ["http://a.unit.invalid",
                                                       "https://a.unit.invalid:8888"]
    state = browser_state.sanitize(plugin, {
        "cookies": [{"domain": h} for h in hosts], "origins": [{"origin": o} for o in origins],
    }, {o: {"key": "demo"} for o in origins})
    assert [c["domain"] for c in state["storage_state"]["cookies"]] == hosts[:3]
    assert [o["origin"] for o in state["storage_state"]["origins"]] == origins[1:3]
    assert list(state["sessionStorage"]) == origins[1:3]
    assert browser_state.decode(plugin, json.dumps(state)) == state
    with pytest.raises(ValueError):
        browser_state.sanitize(plugin, state["storage_state"], {origins[1]: {"a": 3}})


def test_domain_boundary():
    rules = domains(" UNIT.invalid.,test.invalid")
    plugin = replace(sample(), force_direct=False)
    assert direct(plugin, rules)
    assert direct(replace(plugin, domain="sub.unit.invalid"), rules)
    assert not direct(replace(plugin, domain="aunit.invalid"), rules)
    assert not direct(replace(plugin, domain="unit.invalid.evil"), rules)
    assert direct(sample(), ())
    for raw in ("*", "a..b", "x,", ".a", "x:80"):
        with pytest.raises(ValueError):
            domains(raw)


def test_credentials(cfg):
    raw = "http://alice:secret%21@localhost:9000"
    parsed = proxy_options(raw)
    assert parsed == {"server": "http://localhost:9000", "username": "alice",
                      "password": "secret!"}
    assert "secret" not in repr(replace(cfg, browser_proxy=raw))
    for value in ("socks5://alice:secret@localhost:8", "http://bad", "invalid",
                  "http://localhost:90/?secret", "http://a:2@b:9#secret"):
        with pytest.raises(StartupError) as info:
            replace(cfg, browser_proxy=value)
        assert "secret" not in str(info.value)


@pytest.mark.parametrize("status", ["success", "already_signed", "failed", "uncertain",
                                    "needs_action"])
def test_encrypted_rotation(app, status):
    key = seed(app)
    rt = app.runtime
    vault = app.storage.vault
    with app.storage.transaction() as db:
        run = executions.manual(db, rt.sessions, key, rt.plugins, rt.executor, rt.clock())
        row = executions.claim(db, rt.plugins, rt.clock())

    async def finish(job):
        job.before_send()
        return executions.Outcome(status, forums=(("猫\u202e吧", "success"),
                                                 ("TOKEN=PRIVATE", "failed"),
                                                 ("DROP", "http://private")),
                                  refreshed="ROTATED")

    rt.executor.actions.append(finish)
    asyncio.run(executions.perform(app.storage, row, rt.plugins["isolated"], rt.executor, rt.clock))
    with app.storage.transaction(read=True) as db:
        blob = db.execute("SELECT secret FROM accounts WHERE id=?", (key,)).fetchone()[0]
        assert b"ROTATED" not in blob
        updated = vault.open("account", key, "login", blob)
        ok = status in ("success", "already_signed")
        expected = "ROTATED" if ok else "SYNTHETIC_LOGIN_PRIVATE"
        assert updated == expected
        forums = db.execute("SELECT forums FROM runs WHERE id=?", (run["run_id"],)).fetchone()[0]
        assert json.loads(forums) == [{"name": "猫吧", "result": "成功"},
                                      {"name": "第 2 项", "result": "失败"}]


def test_parent_cookie_scope():
    plugin = replace(sample(), domain="tieba.baidu.com", login_hosts=("passport.baidu.com",))
    good = [".baidu.com", "baidu.com", "BAIDU.COM", "passport.baidu.com"]
    bad = ["baidu.com.evil", "fakebaidu.com", ".com", "com", "..baidu.com", "www.baidu.com"]
    cookies = [dict(domain=h, name="key", value="demo") for h in good + bad]
    storage = dict(cookies=cookies, origins=[])
    assert browser_state.sanitize(plugin, storage, {})["storage_state"]["cookies"] == cookies[:4]
    for others in [(), ("tieba.baidu.com",), ("other.invalid",)]:
        data = browser_state.sanitize(replace(plugin, login_hosts=others), storage, {})
        assert [c["domain"] for c in data["storage_state"]["cookies"]] == [".baidu.com"]
    plugin = replace(plugin, domain="a.sub.baidu.com", login_hosts=("b.sub.baidu.com",))
    assert not browser_state.sanitize(plugin, dict(cookies=cookies[1:2], origins=[]), {})[
        "storage_state"]["cookies"]


@pytest.mark.parametrize("name", [None, 1, False])
def test_bad_names_rejected(name):
    storage = dict(cookies=[dict(domain=sample().domain, name=name, value="demo")], origins=[])
    with pytest.raises(ValueError):
        browser_state.serialize(sample(), storage, {})


def test_capture_cannot_replace_old_state_on_error():
    from unittest.mock import AsyncMock

    from playwright.async_api import Error

    page = AsyncMock()
    page.evaluate.side_effect = Error("Execution context was destroyed")
    with pytest.raises(Error):
        asyncio.run(browser_state.capture(sample(), page, {}))
    page.context.storage_state.assert_not_called()
