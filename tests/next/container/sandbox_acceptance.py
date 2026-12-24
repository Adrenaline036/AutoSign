"""离线容器内记录浏览器子进程隔离证据。"""

import json

from docker_harness import write

RULES = ("check", "chroot", "pid", "user", "zygote")

CHECK = """
import os,json
from pathlib import Path

def identity(p):
    fields = dict(line.split(':',1) for line in (p/'status').read_text().splitlines())
    assert fields['Uid'].split() == ['10001']*4
    assert int(fields['CapEff'],16)==0
    assert int(fields['NoNewPrivs'])==1 and int(fields['Seccomp'])==2
    return dict(status={k:fields[k].strip() for k in
                ('Uid','NSpid','CapEff','NoNewPrivs','Seccomp','Seccomp_filters')},
                ns={n:os.readlink(p/'ns'/n) for n in ('user','pid','net')})

def verify():
    parent=identity(Path('/proc/self'))
    rows=[]
    utility=False
    for p in Path('/proc').glob('[0-9]*'):
        try:
            args=(p/'cmdline').read_bytes()
            if b'--type=utility' in args:
                utility=True
            if b'--type=renderer' in args:
                row=identity(p)
                assert all(parent['ns'][k]!=v for k,v in row['ns'].items())
                filters=int(parent['status']['Seccomp_filters'])
                assert int(row['status']['Seccomp_filters'])>filters
                rows.append(row)
        except (FileNotFoundError, ProcessLookupError):
            continue
    assert rows and utility
    print(json.dumps(dict(parent=parent,renderers=rows,utility=utility)))
"""

EXECUTOR = """
import asyncio
from types import SimpleNamespace
from autosign.browser import BrowserExecutor

async def run():
    executor=BrowserExecutor(SimpleNamespace(browser_proxy=None,direct_domains=''))
    try:
        b=await executor.acquire(SimpleNamespace(force_direct=True,domain='unit.invalid'))
        page=await b.new_page()
        await page.set_content('<p>offline</p>')
        assert await page.inner_text("p")=="offline"
        verify()
    finally:
        await executor.close()
asyncio.run(run())
"""


def audit(c, automatic=False):
    result = json.loads(c.execute(CHECK + (EXECUTOR if automatic else "verify()")))
    write(c.folder, "automatic.json" if automatic else "native.json", result)
    print("renderers", len(result["renderers"]))
