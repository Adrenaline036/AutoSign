"""隔离验收的状态与会话边界。"""

import json
import time
from http.client import HTTPConnection

from acceptance_browser import add
from acceptance_resources import interrupted, snapshot
from docker_harness import command, write


def post(c, path, payload=None, status=200, origin=None):
    conn = HTTPConnection("127.0.0.1", c.port, timeout=30)
    try:
        conn.request("POST", "/api/v1/"+path, json.dumps(payload or {}),
                     {"Host": c.host, "Origin": origin or c.origin,
                      "Content-Type": "application/json"})
        response = conn.getresponse()
        value = response.read()
        assert c.key.encode() not in value and b"SYNTHETIC_PRIVATE" not in value
        data = json.loads(value)
        assert response.status == status, (response.status, data.get("code"))
        return data
    finally:
        conn.close()


def fresh(c, degraded):
    data = c.get("/api/v1/bootstrap")
    assert data["system"]["version"] == "AutoSign 1.0.0"
    assert data["accounts"] == [] and len(data["plugins"]) == 4
    plugin = data["plugins"][0]["id"]
    body = dict(plugin_id=plugin, label="隔离", enabled=False)
    post(c, "accounts", body, 403, "https://foreign.invalid")
    if degraded:
        key = post(c, "accounts", body)["id"]
        failure = post(c, "accounts/"+key+"/login-session", {}, 503)
        assert failure == {"code": "UNAVAILABLE"} and c.get("/healthz") == {"ok": True}
    write(c.folder, "bootstrap.json", dict(plugins=data["plugins"], degraded=degraded))


def private_checks(c):
    assert command("inspect", "--format", '{{index .Config.Labels "autosign.100"}}',
                   c.cid).decode().strip() == c.name
    probe = """
import os,stat,base64,json
from pathlib import Path
p=Path('/work/db/master.key')
s=p.lstat()
assert stat.S_ISREG(s.st_mode) and stat.S_IMODE(s.st_mode)==0o600 and s.st_nlink==1
assert s.st_uid==os.getuid()==10001 and len(base64.urlsafe_b64decode(p.read_bytes()))==32
assert not {'AUTOSIGN_MASTER_KEY','PUBLIC_ORIGIN'} & os.environ.keys()
print(json.dumps([s.st_ino,s.st_mtime_ns]))
"""
    stamp = c.execute(probe)
    command("restart", "--timeout", "12", c.cid)
    c.wait()
    assert c.execute(probe) == stamp
    report = c.execute("""
from autosign.database import Database
from autosign.config import Config
from autosign.crypto import StartupError
from pathlib import Path
from dataclasses import replace
import hashlib,os,base64,json,http.client
def check_bad(kind):
    d=Path('/work')/kind
    d.mkdir()
    cfg=Config(d,'test.sqlite',8000,base64.urlsafe_b64encode(os.urandom(32)).decode())
    Database(cfg).close()
    p=d/'master.key'
    if kind=='link':
        p.symlink_to('/work/db/master.key')
    elif kind=='hard':
        p.hardlink_to(d/'test.sqlite')
    elif kind!='missing':
        with p.open('xb') as f:f.write(cfg.key.encode())
        p.chmod(0o640 if kind=='wide' else 0o600)
    def snapshot():
        return {x.name:(x.lstat().st_mtime_ns,hashlib.sha256(x.read_bytes()).digest())
                for x in d.iterdir() if not x.is_symlink()}
    before=snapshot()
    try:Database(replace(cfg,key=''))
    except StartupError:assert snapshot()==before
    else:raise AssertionError(kind)
for k in ['wide','link','hard','missing']:check_bad(k)
results={}
ips=['192.168.1.10','100.65.1.1','10.22.33.44','172.16.1.1','127.0.0.1']
names=['nas-home','box.example']
for ip in ips+names+['203.0.113.1','bad.invalid','sub.box.example','nas-home2']:
    host=ip+':18080'
    allowed=ip in ips or (ip in names and 'AUTOSIGN_TRUSTED_HOSTS' in os.environ)
    for cross in (False,True):
        h={'Host':host,'Origin':'http://'+('10.2.3.4:18080' if cross else host)}
        conn=http.client.HTTPConnection('127.0.0.1',8000,timeout=4)
        conn.request('GET','/api/v1/bootstrap',headers=h)
        res=conn.getresponse()
        assert res.status==(200 if allowed and not cross else 403)
        results.setdefault(ip,[]).append(res.status)
        assert Path('/work/db/master.key').read_bytes() not in res.read()
        conn.close()
    conn=http.client.HTTPConnection('127.0.0.1',8000,timeout=4)
    conn.request('GET','/?authenticated=123',headers={'Host':host})
    page=conn.getresponse()
    assert page.status==(200 if allowed else 403)
    results[ip].append(page.status)
    conn.close()
print(json.dumps(results))
""")
    write(c.folder, "private.json", dict(restart=True, mode="0600", host=json.loads(report),
                                          rejected=["wide", "link", "hard", "missing"]))


def reconnect(c):
    assert command("inspect", "--format", '{{index .Config.Labels "autosign.100"}}',
                   c.cid).decode().strip() == c.name
    command("restart", "--timeout", "12", c.cid)
    c.wait()
    accounts = c.get("/api/v1/bootstrap")["accounts"]
    assert len(accounts) == 1 and accounts[0]["login_state"] == "verified"
    assert c.key not in str(accounts) and "SYNTHETIC_PRIVATE" not in str(accounts)
    result = c.execute("""
import sqlite3,json
from pathlib import Path
from autosign.crypto import Vault
conn=sqlite3.connect("file:/work/db/autosign019.sqlite?mode=ro",uri=True)
key,blob=conn.execute("select id,secret from accounts").fetchone()
conn.close()
assert b'SYNTHETIC_PRIVATE' not in blob
data=json.loads(Vault(Path('/work/db/master.key').read_text()).open('account',key,'login',blob))
assert data['sessionStorage']['https://unit.invalid']['test']=='offline'
assert any(x['httpOnly'] and x['value']=='SYNTHETIC_PRIVATE'
           for x in data['storage_state']['cookies'])
print("verified")
""")
    assert result.strip() == "verified"
    write(c.folder, "restart.json", dict(encrypted=True, verified=True))


def boundaries(c, p):
    base = snapshot(c, "restart-base")
    for label in ["未识别", "断线"]:
        add(p, label)
    cards = p.locator(".account")
    accounts = c.get("/api/v1/bootstrap")["accounts"]
    keys = {a["label"]: a["id"] for a in accounts}

    def start(name, status=200):
        return post(c, "accounts/"+keys[name]+"/login-session", {}, status)

    def states():
        return {a["label"]: a["login_state"] for a in c.get("/api/v1/bootstrap")["accounts"]}

    result = c.execute("""
from http.client import HTTPConnection
import base64,os,sys,json
results={}
ips=['192.168.1.10','100.65.1.1','10.22.33.44','172.16.1.1','127.0.0.1']
for ip in ips+['nas-home','box.example']:
    host=ip+':18080'
    def request(method,path,ws=False,cross=False):
        h={'Host':host,'Origin':'http://'+('10.2.3.4:18080' if cross else host),
           'Content-Type':'application/json'}
        if ws:h.update({'Connection':'Upgrade','Upgrade':'websocket','Sec-WebSocket-Version':'13',
                        'Sec-WebSocket-Key':base64.b64encode(os.urandom(16)).decode()})
        conn=HTTPConnection('127.0.0.1',8000,timeout=30)
        conn.request(method,'/api/v1/'+path,None if ws else '{}',h)
        r=conn.getresponse()
        return conn,r
    conn,r=request('POST','accounts/'+sys.argv[1]+'/login-session')
    assert r.status==200
    path='login-sessions/'+json.load(r)['id']+'/vnc'
    conn.close()
    for cross in (True,False):
        conn,r=request('GET',path,True,cross)
        assert r.status==(403 if cross else 101),r.status
        results.setdefault(ip,[]).append(r.status)
        r.close()
        conn.close()
    import time
    time.sleep(2)
print(json.dumps(results))
""", keys["断线"])
    write(c.folder, "private-ws.json", json.loads(result))
    orig = states()
    one = start("断线")["id"]
    survivor = snapshot(c, "survivor")
    two = start("未识别")["id"]
    assert one != two and start("测试账号", 409) == {"code": "BUSY"}
    both = snapshot(c, "double")
    assert both["processes"]["Xtigervnc"] == 2 and both["profiles"] == base["profiles"]+2
    assert len(both["ports"]) == len(base["ports"])+4
    assert all(x.startswith("0100007F:") for x in set(both["ports"])-set(base["ports"]))
    prefix = "login-sessions/"
    assert p.evaluate("""sid=>new Promise((resolve,reject)=>{
        const ws=new WebSocket('ws://'+location.host+'/api/v1/login-sessions/'+sid+'/vnc')
        ws.onmessage=e=>{ws.close(); resolve(true)}
        ws.onerror=()=>reject(Error('ws'))
    })""", two)
    time.sleep(2)
    post(c, prefix+two+"/close", dict(save=True, force_save=True), 410)
    assert states() == orig
    single = snapshot(c, "disconnected")
    assert single["processes"]["Xtigervnc"] == 1
    assert single["owned"] == survivor["owned"] and single["ports"] == survivor["ports"]
    assert not post(c, prefix+one+"/close", dict(save=False))["saved"]
    snapshot(c, "released", base)
    for i in range(5):
        sid = start("断线")["id"]
        assert snapshot(c, "open-"+str(i))["profiles"] == 1
        post(c, prefix+sid+"/close", dict(save=False))
        snapshot(c, "closed-"+str(i), base)
    card = cards.filter(has_text="未识别")
    card.get_by_role("button", name="去登录").click()
    p.locator("#save-login:enabled").wait_for(timeout=20000)
    p.wait_for_timeout(1800)
    p.locator("#save-login").click()
    p.locator("#force").wait_for(timeout=25000)
    assert snapshot(c, "waiting")["profiles"] == 1
    p.locator("#force").click()
    card.filter(has_text="待验证").wait_for(timeout=25000)
    assert states() == dict(orig, 未识别="pending")
    snapshot(c, "pending", base)
    write(c.folder, "states.json", states())
    interrupted(c, base)
