import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from conftest import seed
from login_fixtures import state

from autosign.contracts import Problem
from autosign.login import Capture


async def open_session(app, label="测试账号"):
    sessions = app.runtime.sessions
    key = seed(app, label)
    sid = (await sessions.open(key, app.runtime.plugins))["id"]
    return sessions, key, sid


def stored(app, key):
    with app.storage.transaction(read=True) as db:
        row = db.execute("SELECT * FROM accounts WHERE id=?", (key,)).fetchone()
        return row["login_state"], app.storage.vault.open("account", key, "login", row["secret"])


def test_limit_and_idle(app):
    async def scenario():
        sessions, _, first = await open_session(app)
        _, _, second = await open_session(app, "乙")
        with pytest.raises(Problem) as error:
            await open_session(app, "丙")
        assert error.value.code == "BUSY"
        app.runtime.clock.now += 899
        sessions.activity(second)
        app.runtime.clock.now += 1
        await sessions.expire()
        assert first not in sessions.items and second in sessions.items
        await sessions.expire(all_sessions=True)
        assert not sessions.manager.opened

    asyncio.run(scenario())


def test_reservation(app):
    async def scenario():
        sessions, key, sid = await open_session(app)
        entered = asyncio.Event()
        allow = asyncio.Event()

        async def socket(sid, receive, send, ready, lost):
            entered.set()
            await allow.wait()
            ready()
            lost()

        sessions.manager.socket = socket
        task = asyncio.create_task(sessions.socket(sid, None, None))
        await entered.wait()
        assert not sessions.items[sid].connected
        with pytest.raises(Problem):
            await sessions.close(sid, {"save": True})
        with pytest.raises(Problem):
            await sessions.socket(sid, None, None)
        allow.set()
        await task
        assert not sessions.items and stored(app, key)[1] == "SYNTHETIC_LOGIN_PRIVATE"

    asyncio.run(scenario())


@pytest.mark.parametrize("value", [
    Capture("", False), Capture("{}", True), Capture("invalid", False),
    Capture(state(""), False), Capture(state(), 1), None,
    Capture(state().replace("unit.invalid", "other.invalid"), False),
    Capture(json.dumps({"storage_state": {"cookies": [], "origins": []},
                        "sessionStorage": {}}), False),
])
def test_invalid_capture(app, value):
    async def scenario():
        sessions, key, sid = await open_session(app)
        item = sessions.items[sid]
        item.connected = True
        sessions.manager.value = value
        with pytest.raises(Problem) as error:
            await sessions.close(sid, {"save": True})
        assert error.value.code == "SAVE_FAILED" and item.failed and not item.allow_force
        with pytest.raises(Problem):
            await sessions.close(sid, {"save": True, "force_save": True})
        assert stored(app, key)[1] == "SYNTHETIC_LOGIN_PRIVATE"
        await sessions.close(sid, {"save": False})

    asyncio.run(scenario())


def test_force_recaptures(app):
    async def scenario():
        sessions, key, sid = await open_session(app)
        sessions.items[sid].connected = True
        sessions.manager.capture = AsyncMock(side_effect=[Capture(state("A")), Capture(state("B"))])
        with pytest.raises(Problem) as error:
            await sessions.close(sid, {"save": True})
        assert error.value.code == "UNVERIFIED" and sessions.items[sid].allow_force
        assert stored(app, key)[1] == "SYNTHETIC_LOGIN_PRIVATE"
        await sessions.close(sid, {"save": True, "force_save": True})
        assert stored(app, key) == ("pending", state("B"))
        assert sessions.manager.capture.await_count == 2 and not sessions.items

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["expire", "exit", "disconnect", "replace", "timeout"])
def test_race(app, mode):
    async def scenario():
        sessions, key, sid = await open_session(app)
        item = sessions.items[sid]
        item.connected = True
        item.allow_force = True

        async def capture(_):
            await asyncio.sleep(0)
            if mode == "disconnect":
                sessions.lost(item)
            elif mode == "exit":
                sessions.manager.opened.clear()
            elif mode == "expire":
                app.runtime.clock.now += 901
            elif mode == "replace":
                del sessions.items[sid]
            else:
                raise TimeoutError
            return Capture(state(), True)

        sessions.manager.capture = capture
        with pytest.raises(Problem):
            await sessions.close(sid, {"save": True, "force_save": True})
        assert stored(app, key)[1] == "SYNTHETIC_LOGIN_PRIVATE"
        assert not item.allow_force
        await sessions.expire(all_sessions=True)

    asyncio.run(scenario())


def test_release_once(app):
    async def scenario():
        sessions, _, sid = await open_session(app)
        manager = sessions.manager
        manager.release = AsyncMock(wraps=manager.release)
        await asyncio.gather(*(sessions.release(sid) for _ in range(5)))
        manager.release.assert_awaited_once()
        assert not manager.opened and not sessions.items

    asyncio.run(scenario())


@pytest.mark.parametrize("force", [True, False])
def test_incomplete_preserves_login(app, force):
    async def scenario():
        sessions, key, sid = await open_session(app)
        item = sessions.items[sid]
        item.connected = True
        item.allow_force = force
        sessions.manager.capture = AsyncMock(side_effect=Problem("LOGIN_INCOMPLETE", 409))
        with pytest.raises(Problem) as err:
            await sessions.close(sid, {"save": True, "force_save": force})
        assert err.value.code == "LOGIN_INCOMPLETE"
        assert item.failed and not item.allow_force
        assert stored(app, key)[1] == "SYNTHETIC_LOGIN_PRIVATE"
        await sessions.close(sid, {"save": False})

    asyncio.run(scenario())
