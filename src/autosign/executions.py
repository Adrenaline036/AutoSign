import asyncio
import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Protocol
from uuid import uuid4

from . import accounts, notifications
from .contracts import RESULTS, job_time, require
from .schedules import next_slot, wall_time

STAGES = {"open": "打开页面", "verify": "验证登录", "submit": "提交", "result": "确认结果"}
REASONS = {
    "incomplete": "登录状态不完整，请重新登录并等待跳转到贴吧后保存",
    "identity": "未能确认登录状态", "challenge": "请登录或完成验证",
    "fetch": "未能获取关注列表", "parse": "未能识别完整的关注列表",
    "paging": "关注列表分页异常", "limit": "关注列表超出处理上限",
    "rejected": "站点拒绝签到", "rate": "请求过于频繁，请稍后再试",
    "unknown": "未能确认签到结果",
}
STAGES.update(follows="读取关注列表")
FORUM = {"success": "成功", "already_signed": "已签", "unknown": "未确认", "skipped": "未尝试",
         "failed": "失败", "needs_action": "需人工处理", "uncertain": "结果不确定"}


def public_name(raw, index):
    fallback = f"第 {index} 项"
    if not isinstance(raw, str):
        return fallback
    name = "".join(c for c in unicodedata.normalize("NFKC", raw)
                   if not unicodedata.category(c).startswith("C")).strip()
    if (not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9 _·-]{1,32}", name)
            or re.search(r"token|cookie|secret|bearer|passw|bduss|session|tbs|auth|用户ID"
                         r"|https?|www|[0-9]{7}|[a-z0-9_-]{16}", name, re.I)):
        return fallback
    return name


@dataclass(frozen=True)
class Outcome:
    status: str
    retryable: bool = False
    stages: tuple[tuple[str, int], ...] = ()
    forums: tuple[tuple[str, str], ...] = ()
    refreshed: str | None = field(default=None, repr=False)
    reason: str = ""


@dataclass(frozen=True)
class Job:
    plugin: object
    account_id: str
    state: str = field(repr=False)
    before_send: object = field(repr=False)


class Executor(Protocol):
    async def execute(self, job: Job) -> Outcome:
        """实际发出任何签到请求前，必须同步调用 job.before_send()。"""
        ...


def create_run(db, row, plugin, now, local_day=None):
    key = uuid4().hex
    schedule = json.loads(row["schedule"])
    trigger = "定时" if local_day else "手动"
    db.execute("""INSERT INTO runs
        (id,account_id,plugin_id,label,site,trigger,local_day,created,due_at,
         phase,max_retries,retry_delay) VALUES(?,?,?,?,?,?,?,?,?,'queued',?,?)""",
               (key, row["id"], plugin.id, row["label"], plugin.name, trigger, local_day,
                now, now, schedule["max_retries"], schedule["retry_delay_minutes"] * 60))
    return key


def manual(db, sessions, key, plugins, executor, now):
    a = accounts.account(db, key)
    accounts.available(db, key, sessions)
    plugin = plugins.get(a["plugin_id"])
    require(plugin and executor, "UNAVAILABLE", 503)
    require(a["enabled"] and a["secret"] and a["login_state"] in ("verified", "pending"),
            "REQUIRED", 409)
    return {"run_id": create_run(db, a, plugin, now), "state": "running"}


def finalize(db, r, status, now, forums=()):
    key = r["id"]
    db.execute("""UPDATE runs SET phase='done',status=?,finished=?,forums=? WHERE id=?""",
               (status, now, json.dumps(forums), key))
    db.execute("UPDATE accounts SET last_status=?,last_at=? WHERE id=?",
               (status, now, r["account_id"]))
    if status in ("success", "already_signed", "needs_action"):
        state = "expired" if status == "needs_action" else "verified"
        db.execute("UPDATE accounts SET login_state=? WHERE id=?", (state, r["account_id"]))
    notifications.register(db, r, status, now)


def schedule_due(db, sessions, plugins, now):
    rows = db.execute("""SELECT a.* FROM accounts a WHERE enabled=1 AND due_at<=?
                         AND NOT EXISTS (SELECT 1 FROM runs WHERE account_id=a.id
                                         AND finished IS NULL)""", (now,)).fetchall()
    for row in rows:
        key = row["id"]
        plan = json.loads(row["schedule"])
        plugin = plugins.get(row["plugin_id"])
        if not plan["enabled"] or not plugin or sessions.busy(key):
            continue
        # 连续关机多日只补一次，不逐日重放。去重水位独立于历史清理。
        local = job_time(now, plan["timezone"]).date().isoformat()
        due_today = wall_time(local, plan["daily_time"], plan["timezone"]) <= now
        target = max(row["plan_day"], local) if due_today else row["plan_day"]
        previous = row["last_plan_day"]
        day, due = next_slot(plan, now, after=max(previous or target, target))
        db.execute("UPDATE accounts SET plan_day=?,due_at=? WHERE id=?", (day, due, key))
        if previous and previous >= target:
            continue
        db.execute("UPDATE accounts SET last_plan_day=? WHERE id=?", (target, key))
        run = create_run(db, row, plugin, now, target)
        if not row["secret"] or row["login_state"] in ("expired", "empty"):
            r = db.execute("SELECT * FROM runs WHERE id=?", (run,)).fetchone()
            finalize(db, r, "needs_action", now)


def claim(db, plugins, now):
    for r in db.execute("""SELECT * FROM runs WHERE phase IN ('queued','retry') AND due_at<=?
                           ORDER BY due_at,seq""", (now,)):
        if r["plugin_id"] not in plugins:
            continue
        db.execute("""UPDATE runs SET phase='running',started=?,attempt=attempt+1,
                      request_phase='unsent' WHERE id=?""", (now, r["id"]))
        return db.execute("SELECT * FROM runs WHERE id=?", (r["id"],)).fetchone()
    return None


def mark(db, key, attempt):
    updated = db.execute("""UPDATE runs SET request_phase='possible'
                            WHERE id=? AND attempt=? AND phase='running'""", (key, attempt))
    require(updated.rowcount == 1, "BUSY", 409)


def finish(db, key, outcome, now, ms, vault):
    row = db.execute("SELECT * FROM runs WHERE id=? AND phase='running'", (key,)).fetchone()
    if not row:
        return
    status = outcome.status
    possible = row["request_phase"] != "unsent"
    if status not in RESULTS or (possible and status == "failed" and outcome.retryable):
        status = "uncertain" if possible else "failed"
    retry = (status == "failed" and outcome.retryable and not possible
             and row["attempt"] <= row["max_retries"])
    stages = [dict(name=STAGES[k], ms=n) for k, n in outcome.stages
              if k in STAGES and type(n) is int and 0 <= n <= 86400000]
    summary = "确认未发出请求，等待重试" if retry else RESULTS[status]
    if status not in notifications.OK and outcome.reason in REASONS:
        summary = REASONS[outcome.reason] + ("，等待重试" if retry else "")
    db.execute("INSERT INTO attempts VALUES(?,?,?,?)",
               (key, row["attempt"], summary, json.dumps(stages)))
    db.execute("UPDATE runs SET ms=ms+? WHERE id=?", (ms, key))
    if retry:
        db.execute("UPDATE runs SET phase='retry',due_at=? WHERE id=?",
                   (now + row["retry_delay"], key))
        return
    if status in notifications.OK and outcome.refreshed:
        try:
            blob = vault.seal("account", row["account_id"], "login", outcome.refreshed)
        except Exception:
            # 续期失败保留原密文，不改变已确认的业务结果。
            pass
        else:
            db.execute("UPDATE accounts SET secret=? WHERE id=?", (blob, row["account_id"]))
    forums = [dict(name=public_name(name, i), result=FORUM[code])
              for i, (name, code) in enumerate(outcome.forums, 1) if code in FORUM]
    finalize(db, row, status, now, forums)


def recover(db, now, vault):
    db.execute("""UPDATE runs SET receipt='告警送达未确认' WHERE id IN
                  (SELECT run_id FROM notices WHERE state='sending')""")
    db.execute("UPDATE notices SET state='unknown' WHERE state='sending'")
    for row in db.execute("SELECT * FROM runs WHERE phase='running'").fetchall():
        safe = row["request_phase"] == "unsent"
        finish(db, row["id"], Outcome("failed" if safe else "uncertain", safe), now, 0, vault)


async def perform(storage, row, plugin, executor, clock):
    key = row["id"]
    started = time.monotonic()

    def before_send():
        with storage.transaction() as db:
            mark(db, key, row["attempt"])

    try:
        with storage.transaction(read=True) as db:
            a = accounts.account(db, row["account_id"])
            state = storage.vault.open("account", a["id"], "login", a["secret"])
        async with asyncio.timeout(min(3600, plugin.timeout) + 10):
            result = await executor.execute(Job(plugin, a["id"], state, before_send))
        if not isinstance(result, Outcome):
            result = Outcome("uncertain")
    except asyncio.CancelledError:
        # 保留请求阶段，重启时统一判定是否能再次提交。
        raise
    except Exception:
        result = Outcome("failed", retryable=True)
    ms = int((time.monotonic() - started)*1000)
    with storage.transaction() as db:
        finish(db, key, result, clock(), ms, storage.vault)
