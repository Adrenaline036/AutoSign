"""所有写盘用例均在独立证据目录里运行，每次使用新路径并保留现场。"""

import base64
import json
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from autosign.app import Application  # noqa: E402
from autosign.config import Config  # noqa: E402
from autosign.executions import Outcome  # noqa: E402
from autosign.login import Capture  # noqa: E402
from autosign.registry import validate  # noqa: E402

ORIGIN = "http://127.0.0.1:19286"
HEADERS = {"Origin": ORIGIN}
API = "/api/v1"


@pytest.fixture(scope="session")
def artifacts():
    base = ROOT / "local/development/evidence/tests"
    assert base.resolve() == base
    target = base / ("suite-" + uuid.uuid4().hex[:12])
    target.mkdir(parents=True, exist_ok=False)
    print("Evidence:", target.name, flush=True)
    return target


@pytest.fixture
def folder(artifacts):
    path = artifacts / uuid.uuid4().hex[:12]
    path.mkdir()
    return path


@pytest.fixture
def cfg(folder):
    key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    return Config(folder, "next.sqlite", 19286, key)


async def operation(context):
    return True


def sample():
    meta = dict(id="isolated", name="隔离站点", domain="unit.invalid",
                login_url="https://unit.invalid/login", force_direct=True)
    return validate(SimpleNamespace(META=meta, execute=operation, verify=operation))


class Driver:
    def __init__(self):
        self.actions = []
        self.states = []

    async def execute(self, job):
        self.states.append(job.state)
        if self.actions:
            return await self.actions.pop(0)(job)
        job.before_send()
        return Outcome("success", stages=(("submit", 12),), forums=(("测试", "success"),))


class Login:
    def __init__(self):
        self.opened = set()
        self.value = Capture(json.dumps({
            "storage_state": {"cookies": [], "origins": []},
            "sessionStorage": {"https://unit.invalid": {"key": "SYNTHETIC_LOGIN_PRIVATE"}},
        }), True)

    def alive(self, sid):
        return sid in self.opened

    async def start(self, sid, plugin):
        self.opened.add(sid)

    async def release(self, sid):
        self.opened.discard(sid)

    async def capture(self, sid):
        if not self.value:
            raise RuntimeError("SYNTHETIC_LOGIN_PRIVATE")
        return self.value

    async def socket(self, sid, receive, send, ready, lost):
        assert sid in self.opened
        await receive()
        ready()
        await send({"type": "websocket.accept"})
        while (await receive())["type"] != "websocket.disconnect":
            pass


class Clock:
    def __init__(self, now=1797771600):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def app(cfg):
    service = Application(cfg, plugins={"isolated": sample()}, manager=Login(),
                          executor=Driver(), clock=Clock())
    yield service
    service.storage.close()


def post(client, path, data=None, status=200, method="POST"):
    res = client.request(method, API + path, json={} if data is None else data, headers=HEADERS)
    assert res.status_code == status, (res.status_code, res.text)
    return res.json()


def add(client, label="个人账号"):
    return post(client, "/accounts", dict(label=label, enabled=True, plugin_id="isolated"))


def seed(app, label="测试账号"):
    from autosign import accounts

    item = dict(label=label, enabled=True, plugin_id="isolated")
    with app.storage.transaction() as db:
        row = accounts.create(db, app.runtime.plugins, item, app.runtime.clock())
        key = row["id"]
        encrypted = app.storage.vault.seal("account", key, "login", "SYNTHETIC_LOGIN_PRIVATE")
        db.execute("UPDATE accounts SET secret=?,login_state='verified' WHERE id=?",
                   (encrypted, key))
    return key
