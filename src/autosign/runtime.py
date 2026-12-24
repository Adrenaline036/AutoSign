import asyncio
import time

from . import executions, history, notifications
from .login import Sessions

CAPACITY = 4


def seconds():
    return int(time.time())


class Runtime:
    def __init__(self, storage, config, plugins, executor=None, manager=None, clock=seconds):
        self.storage = storage
        self.config = config
        self.plugins = plugins
        self.executor = executor
        self.clock = clock
        self.started = clock()
        self.sessions = Sessions(storage, manager, clock)
        self.jobs = set()
        self.sender = None
        self.worker = None
        self.clean_after = 0
        self.signal = asyncio.Event()
        self.healthy = True
        self.stopping = False

    def start(self):
        with self.storage.transaction() as db:
            executions.recover(db, self.clock(), self.storage.vault)
        self.worker = asyncio.create_task(self.loop())

    def done(self, task):
        self.jobs.discard(task)
        if not task.cancelled() and task.exception() is not None:
            self.healthy = False
        self.signal.set()

    async def step(self):
        now = self.clock()
        await self.sessions.expire()
        pending = []
        with self.storage.transaction() as db:
            if self.executor:
                executions.schedule_due(db, self.sessions, self.plugins, now)
                for _ in range(CAPACITY - len(self.jobs)):
                    row = executions.claim(db, self.plugins, now)
                    if row is None:
                        break
                    pending.append(row)
            notifications.daily(db, now)
            if now >= self.clean_after:
                history.cleanup(db, now)
                self.clean_after = now + 3600
            notify = db.execute("SELECT 1 FROM notices WHERE state='pending' LIMIT 1").fetchone()
        for row in pending:
            plugin = self.plugins[row["plugin_id"]]
            task = asyncio.create_task(executions.perform(
                self.storage, row, plugin, self.executor, self.clock))
            self.jobs.add(task)
            task.add_done_callback(self.done)
        if notify and (self.sender is None or self.sender.done()):
            self.sender = asyncio.create_task(notifications.dispatch(
                self.storage, self.config.bark_origins))
            self.sender.add_done_callback(self.done)

    async def loop(self):
        while self.healthy and not self.stopping:
            self.signal.clear()
            try:
                await self.step()
                async with asyncio.timeout(1):
                    await self.signal.wait()
            except TimeoutError:
                continue
            except Exception:
                self.healthy = False

    async def stop(self):
        self.stopping = True
        self.signal.set()
        tasks = [t for t in (self.worker, self.sender, *self.jobs) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.sessions.expire(all_sessions=True)
        close = getattr(self.executor, "close", None)
        if close:
            await close()
