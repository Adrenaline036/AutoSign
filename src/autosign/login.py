import asyncio
import logging
import secrets
from dataclasses import dataclass, field
from typing import Protocol

from . import accounts, browser_state
from .contracts import Problem, boolean, iso, keys, require

LIFETIME = 900
LIMIT = 2


@dataclass(frozen=True)
class Capture:
    state: str = field(repr=False)
    verified: bool = False


class LoginManager(Protocol):
    async def start(self, sid, plugin): ...
    async def capture(self, sid) -> Capture: ...
    async def release(self, sid): ...
    def alive(self, sid): ...
    async def socket(self, sid, receive, send, ready, lost): ...


@dataclass
class Session:
    account: str
    until: int
    plugin: object
    occupied: bool = False
    closing: asyncio.Task | None = None
    busy: bool = True
    connected: bool = False
    failed: bool = False
    allow_force: bool = False


class Sessions:
    def __init__(self, storage, manager, clock):
        self.storage = storage
        self.manager = manager
        self.clock = clock
        self.items = {}

    def busy(self, key):
        return any(session.account == key for session in self.items.values())

    def get(self, sid):
        session = self.items.get(sid)
        require(session and session.until > self.clock(), "SESSION_EXPIRED", 410)
        require(not session.busy, "BUSY", 409)
        return session

    async def open(self, key, plugins):
        with self.storage.transaction(read=True) as db:
            a = accounts.account(db, key)
            accounts.available(db, key, self)
            plugin = plugins.get(a["plugin_id"])
            require(plugin and self.manager, "UNAVAILABLE", 503)
            require(len(self.items) < LIMIT, "BUSY", 409)
        sid = secrets.token_urlsafe(32)
        session = self.items[sid] = Session(key, self.clock() + LIFETIME, plugin)
        try:
            async with asyncio.timeout(20):
                await self.manager.start(sid, plugin)
                self.check(sid, session, connected=False)
        except BaseException as exc:
            await self.release(sid)
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise Problem("UNAVAILABLE", 503) from None
        session.busy = False
        return dict(id=sid, site_name=plugin.name, expires_at=iso(session.until))

    def activity(self, sid):
        session = self.get(sid)
        require(not session.failed, "DISCONNECTED", 409)
        session.until = self.clock() + LIFETIME
        return {"expires_at": iso(session.until)}

    def check(self, sid, item, *, connected=True):
        require(self.items.get(sid) is item and item.until > self.clock(), "SESSION_EXPIRED", 410)
        require(not item.failed and (item.connected or not connected)
                and self.manager.alive(sid), "DISCONNECTED", 409)

    @staticmethod
    def lost(item):
        item.connected = False
        item.failed = True
        item.allow_force = False

    async def release(self, sid):
        item = self.items.get(sid)
        if item is None:
            return True
        if not item.closing:
            self.lost(item)
            item.busy = True
            item.closing = asyncio.create_task(self.cleanup(sid, item))
        return await asyncio.shield(item.closing)

    async def cleanup(self, sid, item):
        try:
            async with asyncio.timeout(5):
                await self.manager.release(sid)
        except Exception:
            item.until = 0
            item.busy = False
            item.closing = None
            return False
        if self.items.get(sid) is item:
            del self.items[sid]
        return True

    async def expire(self, all_sessions=False):
        for sid, item in list(self.items.items()):
            if all_sessions or (not item.busy and
                                (item.until <= self.clock() or not self.manager.alive(sid))):
                await self.release(sid)

    async def close(self, sid, data):
        keys(data, ("save",), ("force_save",))
        save = boolean(data["save"])
        force = boolean(data.get("force_save", False))
        item = self.get(sid)
        if not save:
            require(not force)
            require(await self.release(sid), "DISCONNECTED", 409)
            return {"saved": False, "verified": False}
        self.check(sid, item)
        require(not force or item.allow_force)
        item.busy = True
        item.allow_force = False
        stage = "LOGIN_CAPTURE_FAILED"
        try:
            async with asyncio.timeout(22):
                result = await self.manager.capture(sid)
            self.check(sid, item)
            if not isinstance(result, Capture) or type(result.verified) is not bool:
                raise ValueError
            browser_state.checked(item.plugin, result.state)
            if not result.verified and not force:
                item.allow_force = True
                raise Problem("UNVERIFIED", 409)
            stage = "LOGIN_PERSIST_FAILED"
            blob = self.storage.vault.seal("account", item.account, "login", result.state)
            with self.storage.transaction() as db:
                self.check(sid, item)
                db.execute("UPDATE accounts SET secret=?,login_state=? WHERE id=?",
                           (blob, "verified" if result.verified else "pending", item.account))
        except asyncio.CancelledError:
            await self.release(sid)
            raise
        except Problem as err:
            if err.code != "UNVERIFIED":
                item.failed = True
            raise
        except Exception:
            logging.warning(stage)
            item.failed = True
            raise Problem("SAVE_FAILED", 503) from None
        finally:
            item.busy = False
        await self.release(sid)
        return {"saved": True, "verified": result.verified}

    async def socket(self, sid, receive, send):
        item = self.get(sid)
        require(not item.failed and not item.occupied, "DISCONNECTED", 409)
        item.occupied = True

        def ready():
            self.check(sid, item, connected=False)
            item.connected = True

        try:
            await self.manager.socket(sid, receive, send, ready, lambda: self.lost(item))
        finally:
            self.lost(item)
            if self.items.get(sid) is item:
                await self.release(sid)
