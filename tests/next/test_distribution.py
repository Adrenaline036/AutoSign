"""发行目录、版本与静态资源契约。"""

import hashlib
import json
import tomllib
from pathlib import Path

from autosign.config import FRONTEND
from autosign.security import ASSETS, static_files

ROOT = Path(__file__).resolve().parents[2]


def test_static_files():
    assert FRONTEND == ROOT / "frontend"
    resources = static_files(FRONTEND)
    assert {"/", *("/"+name for name in ASSETS)} == set(resources)
    for asset in ASSETS:
        assert resources["/"+asset][1] == (FRONTEND/asset).read_bytes()


def test_distribution():
    project = tomllib.loads((ROOT/"pyproject.toml").read_text("utf8"))
    version = project["project"]["version"]
    assert version == "1.0.0"
    assert project["project"]["scripts"]["autosign"] == "autosign.__main__:main"
    wheel = project["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert wheel["force-include"] == {"frontend": "autosign/frontend"}
    assert f'image.version="{version}"' in (ROOT/"Dockerfile").read_text()
    compose = (ROOT/"compose.yaml").read_text("utf8")
    assert f"image: autosign:{version}" in compose
    assert "state0190:/work" in compose and "0.0.0.0:18080:8000" in compose
    assert "no-new-privileges:true" in compose and "cap_drop: [ALL]" in compose
    assert "PUBLIC_ORIGIN" not in compose and "AUTOSIGN_MASTER_KEY" not in compose
    assert 'AUTOSIGN_TRUSTED_HOSTS: "${AUTOSIGN_TRUSTED_HOSTS:-}"' in compose
    locked = (ROOT/"requirements.docker.lock").read_text().splitlines()
    assert set(project["project"]["dependencies"]) <= set(locked)
    assert {"starlette", "httpx"} <= {
        spec.split("==")[0] for spec in project["project"]["optional-dependencies"]["dev"]
    }


def test_profile():
    folder = ROOT/"deploy/seccomp"
    expected = "8307a4c95e99db765fd1b94c3a0415f42385b407833f909e481793e95ecefbf4"
    path = folder/"check-chroot-pid-user-zygote.json"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == expected
    assert path.relative_to(ROOT).as_posix() in (ROOT/"compose.yaml").read_text("utf8")
    raw = (folder/"default.json").read_bytes()
    record = json.loads((folder/"sources.json").read_bytes())
    assert len(raw) == record["size"] == 13470
    assert hashlib.sha256(raw).hexdigest() in record["sources"].values()
    official, shipped = json.loads(raw), json.loads(path.read_bytes())
    extra = shipped["syscalls"][len(official["syscalls"]):]
    assert [r["names"][0] for r in extra] == ["clone", "clone", "unshare", "clone", "chroot"]
    shipped["syscalls"] = shipped["syscalls"][:-len(extra)]
    assert shipped == official
