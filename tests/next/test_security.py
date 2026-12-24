import asyncio
from dataclasses import replace

import pytest
from conftest import API, HEADERS, ORIGIN
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from autosign import security
from autosign.app import Application
from autosign.contracts import Problem
from autosign.crypto import StartupError


@pytest.mark.parametrize("origin", ["", "null", "https://127.0.0.1:19286", "http://127.0.0.1",
                                   "http://wrong.invalid:19286", ORIGIN + "/", ORIGIN + "@x"])
def test_reject_untrusted_origin(app, origin):
    with TestClient(app, base_url=ORIGIN) as client:
        headers = {"Origin": origin} if origin else {}
        for method in ["POST", "PUT", "PATCH", "DELETE"]:
            r = client.request(method, API+"/accounts", json={}, headers=headers)
            assert r.status_code == 403 and r.json() == {"code": "INVALID"}
        with pytest.raises(WebSocketDisconnect):
            url = "ws://127.0.0.1:19286" + API + "/login-sessions/invalid/vnc"
            with client.websocket_connect(url, headers=headers):
                pytest.fail("意外接受连接")


def test_headers_and_limits(app, caplog):
    token = "SECRET_DO_NOT_ECHO"
    with TestClient(app, base_url=ORIGIN) as client:
        url = API+"/accounts"
        for headers in [[("origin", ORIGIN)]*2, [("host", "wrong")],
                        [("host", "127.0.0.1:19286")]*2, [("x-forwarded-host", "x")]]:
            assert client.post(url, headers=headers, json={}).status_code == 403
        assert client.get("/", headers={"Host": "other.invalid"}).status_code == 403
        r = client.post(url, headers=HEADERS, content=token)
        assert r.status_code == 415
        headers = dict(HEADERS, **{"Content-Type": "application/json"})
        for body in [token, "null", "[]", '{"a":1,"a":2}', '{"a":NaN}', '{"token":"'+token+'"}']:
            r = client.post(url, headers=headers, content=body)
            assert r.status_code == 400 and r.json() == {"code": "INVALID"}
        assert client.post(url, headers=HEADERS, json={"a": "x"*17000}).status_code == 413
        assert token not in caplog.text


def test_assets(app):
    with TestClient(app, base_url=ORIGIN) as client:
        for name in security.ASSETS:
            response = client.get("/"+name)
            assert response.content == (app.config.frontend/name).read_bytes()
            assert "access-control-allow-origin" not in response.headers
            assert response.headers["cache-control"] == "no-store"
        icon = client.get("/favicon.svg")
        assert icon.status_code == 200
        assert icon.headers["content-type"].split(";")[0] == "image/svg+xml"
        assert icon.content == (app.config.frontend/"favicon.svg").read_bytes()
        assert client.get("/other.svg").status_code == 404
        for name in ("/docs", "/openapi.json", "/.env", "/local", "/tools", "/data/x",
                     "/%2e%2e/pyproject.toml", "/styles%2fapp.css", "/novnc/core/rfb.js"):
            assert client.get(name).status_code == 404
        assert client.get("/healthz").json() == {"ok": True}
        assert client.get(API+"/bootstrap").json()["plugins"][0]["domain"] == "unit.invalid"


def test_proxy(cfg):
    cfg = replace(cfg, proxy="127.0.0.1", public_origin="https://private.invalid")
    app = Application(cfg)
    trusted = {"x-forwarded-host": "private.invalid", "x-forwarded-proto": "https",
               "Origin": "https://private.invalid"}
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 3300)) as client:
        assert client.get("/healthz", headers=trusted).status_code == 200
        assert client.get("/healthz").status_code == 403
        assert client.post(API+"/accounts", json={}, headers=trusted).status_code == 400
        wrong = dict(trusted, **{"x-forwarded-proto": "http"})
        assert client.get("/healthz", headers=wrong).status_code == 403
    with pytest.raises(Problem):
        security.check(dict(method="GET", scheme="http", client=("127.0.0.2", 3300),
                            headers=[(k.encode(), v.encode()) for k, v in trusted.items()]
                            + [(b"host", b"private.invalid")]), cfg)


def test_chunk_limit():
    async def receive():
        return {"type": "http.request", "body": b" " * 9000, "more_body": True}

    with pytest.raises(Problem) as err:
        asyncio.run(security.payload(receive, {b"content-type": "application/json"}))
    assert err.value.status == 413


def test_forged_socket_on_live_session(app):
    from conftest import add, post

    with TestClient(app, base_url=ORIGIN) as client:
        item = add(client)
        key = post(client, f"/accounts/{item['id']}/login-session")["id"]
        path = "ws://127.0.0.1:19286" + API + f"/login-sessions/{key}/vnc"
        for origin in ("null", "https://127.0.0.1:19286", "http://other.invalid"):
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect(path, headers={"Origin": origin}):
                    pytest.fail("意外允许跨源连接")
            assert not app.runtime.sessions.items[key].connected
        with client.websocket_connect(path, headers=HEADERS):
            assert app.runtime.sessions.items[key].connected
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect(path, headers=HEADERS):
                    pytest.fail("重复连接抢占会话")
            assert app.runtime.sessions.items[key].connected


def test_static_link_is_rejected(folder):
    from autosign.crypto import StartupError

    file = folder / "unlisted"
    with file.open("xb") as stream:
        stream.write(b"private")
    alias = folder / "index.html"
    try:
        alias.symlink_to(file)
    except OSError:
        alias.hardlink_to(file)
    with pytest.raises(StartupError):
        security.static_files(folder)


PRIVATE_IPS = ["127.0.0.1", "10.1.2.3", "172.16.0.1", "172.31.255.254", "192.168.1.2",
               "100.64.0.1", "100.127.255.254"]


@pytest.mark.parametrize("ip", PRIVATE_IPS + ["nas-home", "box.example"])
@pytest.mark.parametrize("names", ["", " NAS-Home, box.example "])
def test_private_origin(app, ip, names):
    app.config = replace(app.config, private_port=18080, trusted_hosts=names)
    if not names and ip not in PRIVATE_IPS:
        with TestClient(app, base_url=f"http://{ip}:18080") as client:
            assert client.get("/").status_code == 403
        return
    host = ip + ":18080"
    target = "http://" + host
    headers = {"Origin": target}
    with TestClient(app, base_url=target) as client:
        assert client.get(API+"/bootstrap").status_code == 200
        r = client.post(API+"/accounts", json={"label": "local", "plugin_id": "isolated",
                                               "enabled": False}, headers=headers)
        assert r.status_code == 200
        account = r.json()["id"]
        sid = client.post(f"{API}/accounts/{account}/login-session", json={},
                          headers=headers).json()["id"]
        path = "ws://" + host + API + f"/login-sessions/{sid}/vnc"
        for wrong in ("null", "http://10.2.3.4:18080", target+"/", "https://"+host, ""):
            other = {"Origin": wrong} if wrong else {}
            assert client.post(API+"/accounts", headers=other, json={}).status_code == 403
            if other:
                assert client.get("/", headers=other).status_code == 403
            with pytest.raises(WebSocketDisconnect), client.websocket_connect(path, headers=other):
                pytest.fail("跨来源连接")
        with client.websocket_connect(path, headers=headers):
            assert app.runtime.sessions.items[sid].connected


@pytest.mark.parametrize("host", [
    "0.0.0.0", "127.1", "0177.0.0.1", "127.00.0.1", "localhost", "example.com", "[::1]",
    "100.63.255.255", "100.128.0.0", "172.15.255.255", "172.32.0.0", "1.1.1.1",
    "169.254.1.1", "192.168.0.1.invalid", "10.0.0.1@10.0.0.2", "10.0.0.1:8000",
])
def test_host_boundary(cfg, host):
    cfg = replace(cfg, private_port=18080)
    with pytest.raises(Problem) as err:
        security.check(dict(headers=[(b"host", host.encode()+b":18080")],
                            method="GET", scheme="http"), cfg)
    assert err.value.status == 403


def test_private_strict(cfg):
    for args in [dict(private_port=8000), dict(public_origin=ORIGIN, private_port=18080),
                 dict(proxy="127.0.0.1", private_port=18080)]:
        with pytest.raises(StartupError):
            replace(cfg, **args)
    cfg = replace(cfg, private_port=18080)
    host = (b"host", b"10.0.0.1:18080")
    source = (b"origin", b"http://10.0.0.1:18080")
    for fields in [[host, host], [source, source, host], [(b"host", b"10.0.0.1")],
                   [(b"host", b"10.0.0.1:8000")], [(b"host", b"10.0.0.1:018080")],
                   *[[host, (k, b"x")] for k in (b"forwarded", b"x-forwarded-for",
                                                 b"x-forwarded-proto", b"x-forwarded-host")]]:
        with pytest.raises(Problem):
            security.check(dict(headers=fields, method="GET", scheme="http"), cfg)


@pytest.mark.parametrize("bad", [
    " ", "host,", ",host", "one,,two", "host.", "host..test", "http://nas",
    "nas:18080", "nas/login", "nas?x", "nas#x", "foo@nas", "-nas", "nas-",
    "a_b", "*.home", "x\tnas", "K", "私网", "a"*64, ("a"*63+".")*3+"a"*62,
    "127.0.0.1", "1.1.1.1", "[::1]", "0x7f000001", "127.1", "2130706433",
    "0177.0.0.1", "n.123", "n.0xFF", "0x", "nas,::1",
])
def test_invalid_names(cfg, bad):
    with pytest.raises(StartupError):
        replace(cfg, private_port=18080, trusted_hosts=bad)


def test_host_configuration(cfg):
    long_name = ("a"*63+".")*3+"a"*61
    cfg = replace(cfg, private_port=18080, trusted_hosts=" Box, BOX , " + long_name)
    assert cfg.allowed_names == {"box", long_name}
    for port in (18080, 0):
        for proxy in ("", "127.0.0.1"):
            with pytest.raises(StartupError):
                replace(cfg, private_port=port, public_origin=ORIGIN, proxy=proxy)
    with pytest.raises(StartupError):
        replace(cfg, private_port=0)


def test_exact_hosts(app):
    short = "box:18080"
    base = "http://" + short
    app.config = replace(app.config, private_port=18080)
    with TestClient(app, base_url=base) as client:
        assert client.get("/").status_code == 403
        app.config = replace(app.config, trusted_hosts="box,store.example")
        for host in ("box.test", "mybox", "box2", "box.", "a.store.example", "example",
                     "store.example.org", "1.2.3.4", "BOX", "store"):
            assert client.get("/", headers={"Host": host+":18080"}).status_code == 403
        for headers in [[("host", short)]*2, [("origin", base)]*2, [("host", "box:8000")],
                        [("forwarded", "host=box")], [("x-forwarded-host", short)],
                        [("origin", "http://store.example:18080")]]:
            assert client.get("/", headers=headers).status_code == 403
        for host in (short, "store.example:18080", "10.0.0.1:18080", "100.64.0.1:18080"):
            assert client.get("/?authenticated=123", headers={"host": host}).status_code == 200
            same = {"host": host, "origin": "http://"+host}
            assert client.get("/", headers=same).status_code == 200
        for origin in ("http://10.0.0.1:18080", "http://store.example:18080"):
            assert client.post(API+"/accounts", headers={"origin": origin},
                               json={}).status_code == 403
