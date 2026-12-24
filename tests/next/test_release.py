"""公开源码契约。仅解析仓库内文件和合成的分发参数。"""

import hashlib
import re
import struct
import tomllib
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "https://github.com/Adrenaline036/AutoSign"
VERSION = "1.0.0"
IMAGE = "ghcr.io/adrenaline036/autosign:" + VERSION
PLATFORM = "linux-amd64"
ZIP_NAMES = [f"AutoSign-{VERSION}-{PLATFORM}-{name}.zip" for name in ("Online", "NAS")]
SUMS = f"AutoSign-{VERSION}-SHA256SUMS.txt"
TAR = f"autosign-{VERSION}-{PLATFORM}.tar"
DOCS = [ROOT / name for name in (
    "README.md", "CHANGELOG.md", "CONTRIBUTING.md", "SECURITY.md", "THIRD_PARTY_NOTICES.md",
    "docs/install.md", "docs/development.md", "docs/architecture.md", "docs/plugins.md",
    "docs/release.md", "docs/release-notes.md", ".github/ISSUE_TEMPLATE/bug_report.md",
    ".github/ISSUE_TEMPLATE/feature_request.md",
)]


def read(name):
    return (ROOT / name).read_text(encoding="utf8")


def test_ci_scope():
    workflow = read(".github/workflows/ci.yml")
    assert "permissions:\n  contents: read\njobs:" in workflow
    assert "persist-credentials: false" in workflow and "runs-on: ubuntu-26.04" in workflow
    assert "python -m ruff check src tests tools" in workflow
    phases = ["playwright install --with-deps chromium", "python tests/next/login_fixtures.py",
              "for run in 1 2 3", "test_login_capture.py::test_real_cdp_twice",
              "- run: python -m pytest --tb=short\n"]
    indexes = [workflow.index(phase) for phase in phases]
    assert indexes == sorted(indexes)
    for token in ("--no-sandbox", "continue-on-error", "||", "secrets.", "docker ",
                  "pull_request_target", "apparmor_restrict", "sudo ", "sysctl"):
        assert token not in workflow


def test_build_identity():
    docker = read("Dockerfile")
    assert tomllib.loads(read("pyproject.toml"))["project"]["version"] == VERSION
    assert "AutoSign " + VERSION in read("src/autosign/app.py")
    assert "COPY LICENSE /app/LICENSE" in docker
    assert 'org.opencontainers.image.source="' + SOURCE + '"' in docker
    assert 'org.opencontainers.image.version="' + VERSION + '"' in docker
    assert docker.index("\nARG VCS_REF\n") < docker.index('image.revision="${VCS_REF}"')
    assert re.search(r"^FROM [\w:.-]+@sha256:[0-9a-f]{64}$", docker, re.M)
    instructions = read("docs/release.md")
    for step in ("git rev-parse HEAD", "--provenance=mode=min",
                 '--build-arg VCS_REF="$RELEASE_COMMIT"',
                 "--platform linux/amd64", "--tag " + IMAGE, "v1.0.0"):
        assert step in instructions


def test_licenses():
    notices = read("THIRD_PARTY_NOTICES.md")
    assert "MIT License" in read("LICENSE")
    upstream = read("deploy/seccomp/LICENSE").encode()
    assert hashlib.sha256(upstream).hexdigest() == (
        "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
    )
    for package in read("requirements.docker.lock").splitlines():
        assert package.split("==", 1)[0].lower() in notices.lower()
    for term in ("seccomp/v0.2.3", "派生策略", "对应源码", "Chromium", "TigerVNC", "noVNC"):
        assert term in notices


def image_reference(online, digest=""):
    compose = read("compose.online.yaml" if online else "compose.nas.yaml")
    reference, = re.findall(r"^    image: (.+)$", compose, re.M)
    if online:
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("digest")
        reference, count = re.subn(r"\$\{AUTOSIGN_IMAGE_SHA256:\?[^}]+}", digest, reference)
        assert count == 1
    return reference


@pytest.mark.parametrize("digest", ["", "a" * 63, "a" * 65, "A" * 64, "x" * 64, "sha256:"+"a"*64])
def test_digest_required(digest):
    with pytest.raises(ValueError, match="digest"):
        image_reference(True, digest)


def test_deployment():
    digest = "d" * 64
    assert image_reference(True, digest) == f"{IMAGE}@sha256:{digest}"
    assert image_reference(False) == IMAGE
    online, offline = read("compose.online.yaml"), read("compose.nas.yaml")
    assert re.sub(r"    image: .+\n", "", online) == offline.replace(
        f"    image: {IMAGE}\n    pull_policy: never\n", ""
    )
    for item in ("name: autosign-0190", "platform: linux/amd64", "cap_drop: [ALL]",
                 "- no-new-privileges:true", 'user: "10001:10001"', "- state0190:/work",
                 "- seccomp=./deploy/seccomp/check-chroot-pid-user-zygote.json"):
        assert [s.strip() for s in online.splitlines()].count(item) == 1
    assert re.findall(r'^\s+- "(.+)"$', online, re.M) == ["127.0.0.1:18080:8000"]
    assert all(key not in online for key in ("build:", "privileged:", "network_mode:",
                                             "docker.sock", "env_file:", "0.0.0.0", "cap_add:"))


def test_attachment_list():
    plan = read("docs/release.md")
    release = read("docs/release-notes.md")
    guide = read("docs/install.md")
    files = re.findall(r"^\| `(AutoSign-.*?)` \|", release, re.M)
    assert files == [*ZIP_NAMES, SUMS]
    for name in files:
        assert name in plan and name in guide
    assert f"docker save -o {TAR} {image_reference(False)}" in plan
    assert f"docker load -i {TAR}" in guide and f"docker image inspect {IMAGE}" in guide
    assert "sha256sum " + " ".join(ZIP_NAMES) + " > " + SUMS in plan
    manifest, = re.findall(r"```text\n(.+?)\n```", plan, re.S)
    base = ["compose.yaml", "README.md", "IMAGE_ID.txt", "LICENSE", "THIRD_PARTY_NOTICES.md"]
    assert sorted(manifest.splitlines()) == sorted([
        *base, "SHA256SUMS.txt", "deploy/seccomp/LICENSE", "deploy/seccomp/sources.json",
        "deploy/seccomp/default.json", "deploy/seccomp/check-chroot-pid-user-zygote.json",
    ])


def test_document_links():
    for doc in DOCS:
        body = read(doc)
        assert body.strip()
        links = re.findall(r"\]\(([^)\s]+)\)", body) + re.findall(r'<img [^>]*src="([^"]+)"', body)
        for link in links:
            if link.startswith(("https://", "http://127.0.0.1:18080/")):
                assert "/releases/download/v1.0.0" not in link
                continue
            name, _, anchor = link.partition("#")
            target = (doc.parent / name).resolve() if name else doc
            assert target.is_relative_to(ROOT) and target.is_file(), link
            assert not {"local", ".agents", ".git", ".venv"} & set(target.relative_to(ROOT).parts)
            if anchor:
                assert re.search("^#+ " + re.escape(anchor) + "$", read(target), re.M), link
    for module in re.findall(r"`(\w+\.py)`", read("docs/architecture.md")):
        assert (ROOT / "src" / "autosign" / module).is_file()


@pytest.mark.parametrize("view", ["overview", "history", "login"])
@pytest.mark.parametrize(("width", "height"), [(1440, 900), (390, 844)])
def test_public_png(view, width, height):
    name = f"docs/images/{view}-{width}.png"
    assert name in read("README.md")
    data = (ROOT / name).read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    offset, chunks = 8, []
    while offset < len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        end = offset + 8 + size
        assert kind in (b"IHDR", b"IDAT", b"IEND")
        assert zlib.crc32(data[offset+4:end]) == struct.unpack_from(">I", data, end)[0]
        if kind == b"IHDR":
            assert size == 13
            assert struct.unpack_from(">II", data, offset+8) == (width, height)
        chunks.append(kind)
        offset = end + 4
    assert offset == len(data)
    assert len(chunks) >= 3
    assert chunks == [b"IHDR", *([b"IDAT"] * (len(chunks)-2)), b"IEND"]
