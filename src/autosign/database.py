import base64
import os
import re
import secrets
import sqlite3
import stat
from contextlib import closing, contextmanager
from pathlib import Path
from threading import RLock

from .config import ROOT, Config
from .crypto import StartupError, Vault

APPLICATION = 0x41534E32
VERSION = 1
SCHEMA = """
CREATE TABLE identity (id INTEGER PRIMARY KEY CHECK(id=1), proof BLOB NOT NULL);
CREATE TABLE accounts (
 id TEXT PRIMARY KEY, plugin_id TEXT NOT NULL, label TEXT UNIQUE NOT NULL,
 enabled INTEGER NOT NULL, login_state TEXT NOT NULL DEFAULT 'empty', secret BLOB,
 schedule TEXT NOT NULL, plan_day TEXT NOT NULL, due_at INTEGER NOT NULL,
 last_status TEXT, last_at INTEGER, last_plan_day TEXT
);
CREATE TABLE runs (
 seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL,
 account_id TEXT NOT NULL REFERENCES accounts ON DELETE CASCADE,
 plugin_id TEXT NOT NULL, label TEXT NOT NULL, site TEXT NOT NULL,
 trigger TEXT NOT NULL, local_day TEXT, created INTEGER NOT NULL, due_at INTEGER NOT NULL,
 phase TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
 started INTEGER, request_phase TEXT NOT NULL DEFAULT 'unsent',
 max_retries INTEGER NOT NULL, retry_delay INTEGER NOT NULL,
 status TEXT, finished INTEGER, ms INTEGER NOT NULL DEFAULT 0, forums TEXT NOT NULL DEFAULT '[]',
 receipt TEXT NOT NULL DEFAULT '未启用通知',
 UNIQUE(account_id, local_day)
);
CREATE UNIQUE INDEX active_run ON runs(account_id) WHERE finished IS NULL;
CREATE INDEX recent_runs ON runs(account_id, finished DESC, seq DESC);
CREATE TABLE attempts (
 run_id TEXT REFERENCES runs(id) ON DELETE CASCADE, ordinal INTEGER NOT NULL,
 summary TEXT NOT NULL, stages TEXT NOT NULL, PRIMARY KEY(run_id, ordinal)
);
CREATE TABLE settings (
 id INTEGER PRIMARY KEY CHECK(id=1), days INTEGER NOT NULL DEFAULT 90,
 max_items INTEGER NOT NULL DEFAULT 300, bark INTEGER NOT NULL DEFAULT 0,
 url BLOB, device BLOB, zone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
 daily TEXT NOT NULL DEFAULT '21:00'
);
CREATE TABLE notices (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, run_id TEXT, created INTEGER NOT NULL,
 state TEXT NOT NULL, body TEXT NOT NULL
);
CREATE INDEX notice_queue ON notices(state,created);
CREATE TABLE summaries (
 day TEXT PRIMARY KEY, cutoff INTEGER NOT NULL, zone TEXT NOT NULL, state TEXT NOT NULL
);
"""
DDL = [sql.strip() for sql in SCHEMA.split(";") if sql.strip()]


def regular(path):
    if path.is_symlink() or not path.is_file() or path.resolve() != path:
        return False
    info = path.lstat()
    return info.st_nlink == 1 and not getattr(info, "st_file_attributes", 0) & 1024


def location(config):
    directory = Path(config.directory)
    name = config.filename
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}\.(db|sqlite3?)", name):
        raise StartupError("需要独立的新数据库文件名")
    if name.lower() == "autosign.db" or directory == ROOT / "data" or not directory.is_absolute():
        raise StartupError("请指定独立的绝对数据目录和库名")
    if directory.resolve() != directory or not directory.is_dir():
        raise StartupError("数据目录须为已创建的真实目录")
    for parent in (directory, *directory.parents):
        if parent.is_symlink() or getattr(parent.lstat(), "st_file_attributes", 0) & 1024:
            raise StartupError("不接受重定向目录")
        if os.path.lexists(parent / "autosign.db") or parent == ROOT / "data":
            raise StartupError("拒绝旧数据卷")
    path = directory / name
    allowed = {"master.key", name, name + "-journal", ".autosign-next.lock"}
    for item in directory.iterdir():
        if item.name not in allowed or not regular(item):
            raise StartupError("目录包含未知文件")
    return path


def file_vault(path, create=False):
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    if create:
        flags |= os.O_WRONLY | os.O_CREAT | os.O_EXCL
    else:
        flags |= os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or not os.path.samestat(info, path.lstat())
                or (os.name == "posix" and (info.st_uid != os.geteuid()
                                            or stat.S_IMODE(info.st_mode) != 0o600))):
            raise StartupError("密钥文件类型、归属或权限异常")
        if create:
            encoded = base64.urlsafe_b64encode(secrets.token_bytes(32))
            if os.write(fd, encoded) != len(encoded):
                raise StartupError("密钥文件写入不完整")
            os.fsync(fd)
            if os.name == "posix":
                parent = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(parent)
                finally:
                    os.close(parent)
        else:
            encoded = os.read(fd, 45)
            if len(encoded) != 44 or info.st_size != 44:
                raise StartupError("密钥文件长度异常")
        return Vault(encoded.decode("ascii"))
    finally:
        os.close(fd)


def signature(conn):
    return sorted(r[0] for r in conn.execute(
        "SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL"
    ))


class Database:
    """一个实例持有一个连接。事务限同步短操作，禁止在事务内等待网络。"""

    def __init__(self, config: Config):
        self._mutex = RLock()
        self._lock = None
        self.conn = None
        try:
            self.path = path = location(config)
            fresh = not any(path.parent.iterdir())
            keyfile = path.parent / "master.key"
            if config.key:
                if os.path.lexists(keyfile):
                    raise StartupError("外置密钥与卷内密钥不能同时使用")
                self.vault = Vault(config.key)
            if fresh:
                self._acquire(True)
                if not config.key:
                    self.vault = file_vault(keyfile, create=True)
                with path.open("xb"):
                    pass
            else:
                if not regular(path) or not regular(path.parent / ".autosign-next.lock"):
                    raise StartupError("数据库初始化不完整")
                if not config.key:
                    if not regular(keyfile):
                        raise StartupError("缺少原密钥，请恢复配套密钥后启动")
                    self.vault = file_vault(keyfile)
                self._preflight()
                self._acquire(False)
                self._preflight()
            self.conn = c = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True,
                                            isolation_level=None, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA trusted_schema=OFF")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA temp_store=MEMORY")
            if c.execute("PRAGMA journal_mode=PERSIST").fetchone()[0] != "persist":
                raise StartupError("数据库日志模式不可用")
            c.execute("PRAGMA synchronous=FULL")
            if fresh:
                self._create()
            self._check(c)
        except Exception as exc:
            self.close()
            if isinstance(exc, StartupError):
                raise
            raise StartupError("数据目录、库格式或独占锁不可用") from None

    def _acquire(self, fresh):
        guard = self.path.parent / ".autosign-next.lock"
        handle = guard.open("xb+" if fresh else "r+b")
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            handle.close()
            raise
        self._lock = handle

    def _preflight(self):
        uri = self.path.as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA temp_store=MEMORY")
            self._check(conn)

    def _check(self, conn):
        if (conn.execute("PRAGMA application_id").fetchone()[0] != APPLICATION
                or conn.execute("PRAGMA user_version").fetchone()[0] != VERSION
                or signature(conn) != sorted(DDL)):
            raise StartupError("无法识别数据库版本或结构")
        row = conn.execute("SELECT proof FROM identity WHERE id=1").fetchone()
        if not row or self.vault.open("database", "1", "proof", row[0]) != "ready":
            raise StartupError("密钥或数据库标识无效")
        if not conn.execute("SELECT 1 FROM settings WHERE id=1").fetchone():
            raise StartupError("数据库配置不完整")

    def _create(self):
        with self.transaction() as db:
            for sql in DDL:
                db.execute(sql)
            db.execute(f"PRAGMA application_id={APPLICATION}")
            db.execute(f"PRAGMA user_version={VERSION}")
            proof = self.vault.seal("database", "1", "proof", "ready")
            db.execute("INSERT INTO identity VALUES(1,?)", (proof,))
            db.execute("INSERT INTO settings(id) VALUES(1)")
            self._check(db)

    @contextmanager
    def transaction(self, *, read=False):
        with self._mutex:
            self.conn.execute("BEGIN" if read else "BEGIN IMMEDIATE")
            try:
                yield self.conn
                self.conn.commit()
            except BaseException:
                self.conn.rollback()
                raise

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None
        if self._lock:
            self._lock.close()
            self._lock = None
