import json

import pytest
import seccomp_profile as profile


@pytest.fixture(autouse=True)
def source():
    return (profile.FOLDER/"default.json").read_bytes()


def test_single_change(source):
    control = profile.candidate(["check", "user", "zygote"])
    derived = profile.candidate(["check", "chroot", "user", "zygote"])
    assert derived["syscalls"].pop() == {"names": ["chroot"], "action": "SCMP_ACT_ALLOW"}
    assert derived == control
    raw = source
    base = json.loads(raw)
    extra = control["syscalls"][len(base["syscalls"]):]
    assert [r["names"] for r in extra] == [["clone"], ["unshare"], ["clone"]]
    assert all(r["args"][0]["op"] == "SCMP_CMP_EQ" for r in extra)
    control["syscalls"] = control["syscalls"][:-3]
    assert control == base
    with pytest.raises(ValueError):
        profile.baseline(raw + b" ")
    with pytest.raises(ValueError):
        profile.candidate(["chroot"])


def test_pid_delta():
    control = profile.candidate(["check", "chroot", "user", "zygote"])
    derived = profile.candidate(["check", "chroot", "pid", "user", "zygote"])
    assert derived["syscalls"].pop(-4) == {
        "names": ["clone"], "action": "SCMP_ACT_ALLOW",
        "args": [{"index": 0, "op": "SCMP_CMP_EQ", "value": 0x20000011}],
    }
    assert derived == control
