"""核对随包策略与受信上游基线。"""

import hashlib
import json

from build_context import ROOT, checked
from docker_harness import command

DIGEST = "536529b665dd0972c37bfb569f5d4ac8a53592e7b00752bc39ff063ca9864c74"
ENGINE = "29.8.2 8af9fe3 linux amd64"
MOBY = "https://raw.githubusercontent.com/moby/moby/8af9fe3/"
MODULE = "https://raw.githubusercontent.com/moby/profiles/seccomp/v0.2.3/seccomp/"
FOLDER = ROOT / "deploy/seccomp"
USER, PID, NET = 0x10000000, 0x20000000, 0x40000000
OPTIONS = {"check": ("clone", USER | 17), "user": ("unshare", USER),
           "zygote": ("clone", USER | PID | NET | 17), "pid": ("clone", PID | 17)}


def engine():
    fmt = "{{.Server.Version}} {{.Server.GitCommit}} {{.Server.Os}} {{.Server.Arch}}"
    if command("version", "--format", fmt).decode().strip() != ENGINE:
        raise ValueError("engine mismatch")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def baseline(data):
    if len(data) != 13470 or digest(data) != DIGEST:
        raise ValueError("unknown profile")
    return json.loads(data)


def candidate(keys):
    return derive(baseline(checked(FOLDER/"default.json").read_bytes()), keys)


def derive(src, keys):
    if not keys or sorted(set(keys)) != list(keys):
        raise ValueError
    if "chroot" in keys and tuple(keys) not in (
        ("check", "chroot", "user", "zygote"),
        ("check", "chroot", "pid", "user", "zygote"),
    ):
        raise ValueError("unexpected control")
    for key in keys:
        if key == "chroot":
            continue
        call, flags = OPTIONS[key]
        src["syscalls"].append(dict(names=[call], action="SCMP_ACT_ALLOW",
                                    args=[dict(index=0, op="SCMP_CMP_EQ", value=flags)]))
    if "chroot" in keys:
        src["syscalls"].append(dict(names=["chroot"], action="SCMP_ACT_ALLOW"))
    return src


def policy(keys):
    engine()
    expected = candidate(keys)
    name = "-".join(keys)
    path = checked(FOLDER/(name+".json"))
    data = path.read_bytes()
    if digest(data) != "8307a4c95e99db765fd1b94c3a0415f42385b407833f909e481793e95ecefbf4":
        raise ValueError("unexpected policy")
    if json.loads(data) != expected:
        raise ValueError("unexpected delta")
    return path, digest(data)
