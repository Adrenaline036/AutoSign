import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import API, HEADERS, ORIGIN, add, post, sample
from starlette.testclient import TestClient

from autosign.app import Application
from autosign.login import Capture


def test_no_drivers(cfg):
    app = Application(cfg, plugins={"isolated": sample()})
    with TestClient(app, base_url=ORIGIN) as client:
        a = add(client)
        for action in ("execute", "login-session"):
            response = post(client, f"/accounts/{a['id']}/{action}", status=503)
            assert response == {"code": "UNAVAILABLE"}
        assert client.get(API+"/executions").json()["total"] == 0
        boot = client.get(API+"/bootstrap").json()
        assert boot["accounts"][0]["runtime_state"] == {"state": "idle"}
        assert boot["system"]["logins"]["used"] == 0


def test_multiple_accounts_and_conflicts(app):
    with TestClient(app, base_url=ORIGIN) as client:
        def request(label):
            return client.post(API+"/accounts", headers=HEADERS,
                               json=dict(label=label, enabled=True, plugin_id="isolated"))

        with ThreadPoolExecutor(max_workers=5) as pool:
            replies = list(pool.map(request, ["共享名"]*5))
            assert sorted(r.status_code for r in replies) == [200, 409, 409, 409, 409]
            assert all(r.status_code == 200 for r in pool.map(request, ["甲", "乙", "丙"]))
        boot = client.get(API+"/bootstrap").json()
        assert len(boot["accounts"]) == 4
        assert "limit" not in boot["plugins"][0]


def test_patch_is_atomic_and_delete_exact(app):
    with TestClient(app, base_url=ORIGIN) as client:
        account = add(client)
        path = "/accounts/" + account["id"]
        enabled = post(client, path, {"enabled": False}, method="PATCH")
        assert enabled == dict(account, enabled=False)
        sched = dict(account["schedule"])
        sched.pop("next_run_at")
        data = dict(label="新名称", enabled=True, schedule=dict(sched, max_retries=6))
        post(client, path, data, 400, "PATCH")
        assert client.get(API+"/bootstrap").json()["accounts"] == [enabled]
        data["schedule"]["max_retries"] = 5
        result = post(client, path, data, method="PATCH")
        assert result["label"] == "新名称" and result["schedule"]["max_retries"] == 5
        for value in ("新名", " 新名称", "个人账号"):
            assert post(client, path+"/delete", {"confirm_label": value}, 400)["code"] == "NAME"
        post(client, path+"/delete", {"confirm_label": "新名称"})
        assert client.get(API+"/bootstrap").json()["accounts"] == []


def test_login_exclusion_and_expiry(app):
    with TestClient(app, base_url=ORIGIN) as client:
        a = add(client)
        path = f"/accounts/{a['id']}"
        login = post(client, path+"/login-session")
        sid = login["id"]
        post(client, path+"/delete", {"confirm_label": a["label"]}, 409)
        for action in ("login-session", "execute"):
            assert post(client, path+"/"+action, status=409) == {"code": "BUSY"}
        post(client, path, {"enabled": False}, 409, "PATCH")
        address = "/login-sessions/" + sid
        app.runtime.clock.now += 42
        assert post(client, address+"/activity")["expires_at"] != login["expires_at"]
        app.runtime.clock.now += 901
        assert post(client, address+"/activity", status=410)["code"] == "SESSION_EXPIRED"
        client.portal.call(app.runtime.sessions.expire)
        assert app.runtime.sessions.items == {}
        second = post(client, path+"/login-session")
        assert not post(client, f"/login-sessions/{second['id']}/close", {"save": False})["saved"]
        assert not app.runtime.sessions.manager.opened


@pytest.mark.parametrize("mode", ["unknown", "failure", "verified"])
def test_login_save(app, mode, caplog):
    manager = app.runtime.sessions.manager
    secret = manager.value.state
    if mode == "unknown":
        manager.value = Capture(secret, False)
    if mode == "failure":
        manager.value = None
    with TestClient(app, base_url=ORIGIN) as client:
        a = add(client)
        path = f"/accounts/{a['id']}"
        sid = post(client, path+"/login-session")["id"]
        address = "/login-sessions/" + sid
        with client.websocket_connect("ws://127.0.0.1:19286"+API+address+"/vnc", headers=HEADERS):
            forced = dict(save=True, force_save=True)
            post(client, address+"/close", forced, 400)
            if mode == "unknown":
                assert post(client, address+"/close", {"save": True}, 409)["code"] == "UNVERIFIED"
                result = post(client, address+"/close", forced)
                assert result == dict(saved=True, verified=False)
            elif mode == "failure":
                assert post(client, address+"/close", {"save": True}, 503)["code"] == "SAVE_FAILED"
                post(client, address+"/close", forced, 409)
                post(client, address+"/close", {"save": False})
            else:
                assert post(client, address+"/close", {"save": True})["verified"]
        response = client.get(API+"/bootstrap")
        assert secret not in response.text and secret not in caplog.text
        assert secret.encode() not in app.storage.path.read_bytes()
        if mode == "failure":
            post(client, path+"/execute", status=409)
            return
        post(client, path+"/execute")
        for _ in range(60):
            rows = client.get(API+"/executions").json()["items"]
            if rows:
                break
            time.sleep(0.02)
        assert app.runtime.executor.states == [secret]
        assert rows[0]["status"] == "success"
        assert secret not in json.dumps(rows)


def test_lost_session_cannot_force(app):
    with TestClient(app, base_url=ORIGIN) as client:
        a = add(client)
        sid = post(client, f"/accounts/{a['id']}/login-session")["id"]
        addr = "/login-sessions/" + sid
        manager = app.runtime.sessions.manager
        manager.value = Capture(manager.value.state, False)
        with client.websocket_connect("ws://127.0.0.1:19286"+API+addr+"/vnc", headers=HEADERS):
            assert post(client, addr+"/close", {"save": True}, 409)["code"] == "UNVERIFIED"
        for _ in range(100):
            if sid not in app.runtime.sessions.items:
                break
            time.sleep(0.01)
        assert sid not in app.runtime.sessions.items
        post(client, addr+"/close", {"save": True, "force_save": True}, 410)
        assert not app.runtime.sessions.manager.opened
