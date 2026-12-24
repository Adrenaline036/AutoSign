import base64
import hashlib
import os
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace

import pytest

from autosign.crypto import StartupError
from autosign.database import APPLICATION, VERSION, Database
from autosign.registry import discover


def fingerprint(folder):
    return {p.name: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in folder.iterdir() if p.is_file()}


def refused(cfg, folder):
    before = fingerprint(folder)
    with pytest.raises(StartupError):
        Database(cfg)
    assert fingerprint(folder) == before


def test_exclusive_and_wrong_key(cfg, folder):
    with closing(Database(cfg)) as db:
        with db.transaction(read=True) as conn:
            assert conn.execute("PRAGMA application_id").fetchone()[0] == APPLICATION
            assert conn.execute("PRAGMA user_version").fetchone()[0] == VERSION
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with pytest.raises(StartupError):
            Database(cfg)
    for key in ("", "abc", base64.urlsafe_b64encode(os.urandom(32)).decode()):
        refused(replace(cfg, key=key), folder)
    with closing(Database(cfg)) as db:
        with pytest.raises(RuntimeError), db.transaction() as conn:
            conn.execute("UPDATE settings SET days=32")
            raise RuntimeError
        assert db.conn.execute("SELECT days FROM settings").fetchone()[0] == 90


@pytest.mark.parametrize("kind", ["old", "other", "unknown", "incomplete", "version", "missing"])
def test_rejected_paths_are_unchanged(cfg, folder, kind):
    if kind == "old":
        with (folder / "autosign.db").open("xb") as f:
            f.write(b"old untouched")
    if kind == "other":
        with (folder / "other").open("xb") as f:
            f.write(b"x")
    if kind in ("unknown", "incomplete", "version"):
        if kind == "version":
            Database(cfg).close()
            with closing(sqlite3.connect(folder / cfg.filename)) as db:
                db.execute("PRAGMA journal_mode=PERSIST")
                db.execute("PRAGMA user_version=22")
        else:
            with (folder / cfg.filename).open("xb") as f:
                f.write(b"SQLite format 3" if kind == "unknown" else b"")
            (folder / ".autosign-next.lock").touch(exist_ok=False)
    if kind == "missing":
        Database(cfg).close()
        cfg = replace(cfg, key="")
    refused(cfg, folder)


def test_filename_and_directory(cfg, folder):
    for name in ("autosign.db", "AUTOSIGN.DB", "../x.db", "db", "file:name"):
        refused(replace(cfg, filename=name), folder)
    refused(replace(cfg, directory=folder.relative_to(folder.parent)), folder)


PLUGIN = """
from ._helper import DOMAIN
META = dict(id="arbitrary",name="独立插件",domain=DOMAIN,
            login_url="https://unit.invalid/sign",force_direct=False)
async def execute(ctx): pass
async def verify(ctx): pass
"""


@pytest.mark.parametrize("case", ["ok", "duplicate", "invalid", "protocol"])
def test_scan_package(folder, case):
    root = folder / ("p" + folder.name)
    root.mkdir()
    source = {"__init__": "", "_helper": 'DOMAIN="unit.invalid"',
              "_ignored": 'raise RuntimeError("private")', "new_site": PLUGIN}
    if case == "duplicate":
        source["second"] = PLUGIN
    if case == "invalid":
        source["new_site"] = PLUGIN.replace("domain=DOMAIN,", "")
    if case == "protocol":
        source["new_site"] = PLUGIN.replace("verify(ctx)", "verify()")
    for name, body in source.items():
        with (root / (name+".py")).open("x", encoding="utf8") as f:
            f.write(body)
    sys.path.insert(0, str(folder))
    try:
        if case == "ok":
            result = discover(root.name)
            assert list(result) == ["arbitrary"]
            assert result["arbitrary"].force_direct is False
        else:
            with pytest.raises(StartupError):
                discover(root.name)
    finally:
        sys.path.remove(str(folder))


def test_auto_key_restart_and_conflict(cfg, folder):
    local = replace(cfg, key="")
    with closing(Database(local)) as db:
        blob = db.vault.seal("account", "1", "login", "offline")
    key = folder / "master.key"
    assert len(base64.b64decode(key.read_bytes(), altchars=b"-_", validate=True)) == 32
    before = fingerprint(folder)[key.name]
    with closing(Database(local)) as db:
        assert db.vault.open("account", "1", "login", blob) == "offline"
    assert fingerprint(folder)[key.name] == before
    refused(cfg, folder)
    refused(replace(cfg, key=key.read_text("ascii")), folder)


def test_concurrent_first_start(cfg, folder):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    gate = Barrier(4)
    cfg = replace(cfg, key="")

    def start():
        gate.wait(timeout=5)
        try:
            return Database(cfg)
        except StartupError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [pool.submit(start) for _ in range(4)]
        winner, = [f.result() for f in results if f.result()]
    winner.close()
    before = fingerprint(folder)["master.key"]
    Database(cfg).close()
    assert before == fingerprint(folder)["master.key"]


@pytest.mark.parametrize("kind", ["alone", "lock", "invalid", "long", "wrong", "hardlink"])
def test_auto_refuse(cfg, folder, kind):
    key = folder / "master.key"
    if kind == "lock":
        (folder / ".autosign-next.lock").touch(exist_ok=False)
    else:
        if kind != "alone":
            Database(cfg).close()
        if kind == "hardlink":
            key.hardlink_to(folder / cfg.filename)
        else:
            with key.open("xb") as f:
                f.write({"invalid": b"x"*44, "long": b"z"*4096}.get(
                    kind, base64.urlsafe_b64encode(os.urandom(32))))
            if os.name == "posix":
                key.chmod(0o600)
    refused(replace(cfg, key=""), folder)
