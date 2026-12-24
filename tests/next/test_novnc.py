from dataclasses import replace

import pytest
from conftest import API, ORIGIN, add, post, sample
from starlette.testclient import TestClient

from autosign.app import Application
from autosign.novnc import assets


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(text.encode())


def test_static(cfg, artifacts):
    root = artifacts/"modules"
    put(root/"core/rfb.js", """import {x} from './other.js'; export default class RFB {}""")
    put(root/"core/other.js", """import '../vendor/lib.js'; export const x=0""")
    put(root/"vendor/lib.js", "export default 1")
    put(root/"core/unlisted.js", "PRIVATE")
    put(root/"core/unlisted.html", "PRIVATE")
    app = Application(replace(cfg, novnc_dir=root))
    with TestClient(app, base_url=ORIGIN) as client:
        for name in ("core/rfb.js", "core/other.js", "vendor/lib.js"):
            response = client.get("/novnc/"+name)
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/javascript")
            assert "default-src 'self'" in response.headers["content-security-policy"]
            assert response.headers["x-content-type-options"] == "nosniff"
        for name in ("core/unlisted.js", "core/unlisted.html", "core/%2e%2e/unlisted.js",
                     "vendor/%2e%2e%2fcore/rfb.js", "core%2frfb.js", "core//rfb.js"):
            assert client.get("/novnc/"+name).status_code == 404
        assert client.post("/novnc/core/rfb.js").status_code == 403


@pytest.mark.parametrize("spec", ["../../secret.js", "../outside.js", "./missing.js",
                                  "https://example.invalid/a.js", "/app.js"])
def test_incomplete_bundle(folder, spec):
    put(folder/"core/rfb.js", f"""import '{spec}'; export default class RFB {{}}""")
    assert not assets(folder)


def test_links(folder):
    outside = folder/"outside"
    put(outside/"core/rfb.js", "export default class RFB {}")
    linked = folder/"linked"
    try:
        linked.symlink_to(outside, target_is_directory=True)
    except OSError:
        pass
    else:
        assert not assets(linked)
    alias = folder/"core/rfb.js"
    alias.parent.mkdir()
    alias.hardlink_to(outside/"core/rfb.js")
    assert not assets(folder)


def test_degraded(cfg):
    app = Application(replace(cfg, novnc_dir=cfg.directory/"absent"),
                      plugins={"isolated": sample()})
    with TestClient(app, base_url=ORIGIN) as client:
        key = add(client)["id"]
        assert post(client, f"/accounts/{key}/login-session", status=503) == {"code": "UNAVAILABLE"}
        assert client.get(API+"/bootstrap").status_code == 200
        assert client.get("/healthz").json() == {"ok": True}
        assert client.get("/").status_code == 200
