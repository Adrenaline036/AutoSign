"""仅统计本次容器的进程、监听口和共享内存，不回显目录名与内容。"""

import json
import time

from docker_harness import write

SNAP = """
import json, os
from pathlib import Path
from collections import Counter
procs = Counter()
for p in Path('/proc').glob('[0-9]*'):
    try:
        name=(p/'comm').read_text().strip()
        if name.startswith(('chrom','Xtiger','matchbox','node')):
            procs[name]+=1
    except (FileNotFoundError,ProcessLookupError):
        pass
ports=[]
for table in ('tcp','tcp6'):
    for line in Path('/proc/net',table).read_text().splitlines()[1:]:
        fields=line.split()
        if fields[3]=='0A':
            ports.append(fields[1])
shm=Path('/dev/shm')
s=os.statvfs(shm)
owned=sorted(p.lstat().st_ino for p in shm.glob('autosign-*'))
other=sorted(p.lstat().st_ino for p in shm.iterdir() if p.lstat().st_ino not in owned)
print(json.dumps(dict(processes=procs,ports=sorted(ports),capacity=s.f_blocks*s.f_frsize,
    used=(s.f_blocks-s.f_bfree)*s.f_frsize,profiles=len(owned),owned=owned,other=other,
    entries=len(list(shm.iterdir())))))
"""


def snapshot(c, name, baseline=None):
    for _ in range(10):
        data = json.loads(c.execute(SNAP))
        if baseline is None or data == baseline:
            break
        time.sleep(0.4)
    write(c.folder, name+".json", data)
    print(name, data, flush=True)
    if baseline:
        assert not baseline["processes"] and not baseline["profiles"]
        assert data == baseline
    return data


def interrupted(c, baseline):
    result = c.execute("""
import asyncio,os,shutil
from types import SimpleNamespace
from autosign.login_process import Desktop
from autosign.login_runtime import LoginRuntime
from autosign.login import Sessions,Session
cfg=SimpleNamespace(browser_proxy=None,direct_domains="")
plugin=SimpleNamespace(domain="unit.invalid",force_direct=True,login_url="about:blank")

async def exercise(mode):
    browser="/missing-browser" if mode=="partial" else shutil.which("chromium")
    child=Desktop(cfg,plugin,shutil.which("Xtigervnc"),browser)
    manager=LoginRuntime(lambda p:child)
    sessions=Sessions(None,manager,lambda:123)
    sessions.items["offline"]=Session("key",122 if mode=="expiry" else 456,plugin,busy=False)
    try:
        await asyncio.wait_for(manager.start("offline",plugin),20)
        assert mode!="partial" and child.alive()
    except FileNotFoundError:
        assert mode=="partial" and child.x and child.wm
    finally:
        assert child.home.is_dir()
        if mode=="parallel":
            await asyncio.gather(*(sessions.release("offline") for _ in range(4)))
        else:
            await sessions.expire(all_sessions=mode!="expiry")
    assert not sessions.items and not manager.desktops and not child.home.exists()
    print(mode)

before=len(os.listdir("/proc/self/fd"))
for mode in ("partial","expiry","parallel","shutdown"):
    asyncio.run(exercise(mode))
assert len(os.listdir("/proc/self/fd"))==before
""")
    assert result.splitlines() == ["partial", "expiry", "parallel", "shutdown"]
    write(c.folder, "interrupted.json", result.splitlines())
    snapshot(c, "after-interrupted", baseline)
