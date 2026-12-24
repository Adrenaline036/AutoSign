import asyncio
import json

from . import bark
from .contracts import RESULTS, job_time, keys, require, text, timing
from .schedules import wall_time

OK = ("success", "already_signed")


def public(db):
    row = db.execute("SELECT * FROM settings").fetchone()
    return dict(bark=dict(enabled=bool(row["bark"]), configured=bool(row["url"] and row["device"]),
                          timezone=row["zone"], daily_time=row["daily"]),
                history=dict(days=row["days"], limit=row["max_items"]))


def configure(db, vault, data, allowed):
    keys(data, ("enabled", "timezone", "daily_time"), ("url", "key"))
    cfg = timing(data)
    url, key = db.execute("SELECT url,device FROM settings").fetchone()
    if data.get("url") not in (None, ""):
        url = vault.seal("bark", "1", "url", bark.service(data["url"], allowed))
    elif url and cfg["enabled"]:
        bark.service(vault.open("bark", "1", "url", url), allowed)
    if data.get("key") not in (None, ""):
        key = vault.seal("bark", "1", "key", text(data["key"], 2048))
    require(url and key, "REQUIRED", 409)
    db.execute("UPDATE settings SET bark=?,url=?,device=?,zone=?,daily=?",
               (cfg["enabled"], url, key, cfg["timezone"], cfg["daily_time"]))
    if not cfg["enabled"]:
        db.execute("UPDATE notices SET state='failed' WHERE state='pending'")
        db.execute("UPDATE summaries SET state='skipped' WHERE state='waiting'")
    return public(db)["bark"]


def credentials(db, vault):
    url, key = db.execute("SELECT url,device FROM settings").fetchone()
    require(url and key, "REQUIRED", 409)
    return dict(url=vault.open("bark", "1", "url", url),
                key=vault.open("bark", "1", "key", key))


def register(db, row, status, now):
    if not db.execute("SELECT bark FROM settings").fetchone()[0]:
        return
    key = row["id"]
    receipt = "已记录正常结果"
    if status not in OK:
        body = f"{row['label']} · {row['site']} · {RESULTS[status]}"
        db.execute("INSERT INTO notices VALUES(?, 'alert', ?, ?, 'pending', ?)",
                   ("alert-" + key, key, now, body))
        receipt = "告警待发送"
    db.execute("UPDATE runs SET receipt=? WHERE id=?", (receipt, key))


def daily(db, now):
    """按简报时区登记日期，跨午夜仍使用原截止时间结算。"""
    cfg = db.execute("SELECT * FROM settings").fetchone()
    if not cfg["bark"]:
        return
    zone = cfg["zone"]
    day = job_time(now, zone).date().isoformat()
    cutoff = wall_time(day, cfg["daily"], zone)
    if now >= cutoff:
        db.execute("INSERT OR IGNORE INTO summaries VALUES(?,?,?,'waiting')", (day, cutoff, zone))
    for item in db.execute("SELECT * FROM summaries WHERE state='waiting'").fetchall():
        settle(db, item["day"], item["cutoff"], now)


def settle(db, day, cutoff, now):
    if db.execute("SELECT 1 FROM runs WHERE finished IS NULL LIMIT 1").fetchone():
        return
    accounts = db.execute("SELECT id,enabled,schedule,plan_day,due_at FROM accounts").fetchall()
    active = success = abnormal = 0
    for account in accounts:
        schedule = json.loads(account["schedule"])
        if not account["enabled"] or not schedule["enabled"]:
            continue
        active += 1
        zone = schedule["timezone"]
        local = job_time(cutoff, zone).date().isoformat()
        due = wall_time(local, schedule["daily_time"], zone)
        if due <= cutoff and (account["due_at"] <= cutoff or account["plan_day"] == local):
            # 已到点的计划可能仍在随机延迟中，包括跨午夜启动的计划。
            return
        midnight = wall_time(local, "00:00", zone)
        # 定时按计划日，手动按启动日。重试共用一次运行，每个账号只取最后一个终态。
        result = db.execute("""
            SELECT status FROM runs WHERE account_id=? AND finished IS NOT NULL AND (
                (local_day=? AND (created<=? OR ?)) OR
                (local_day IS NULL AND created BETWEEN ? AND ?))
            ORDER BY finished DESC,seq DESC LIMIT 1
        """, (account["id"], local, cutoff, due <= cutoff, midnight, cutoff)).fetchone()
        if result:
            if result["status"] in OK:
                success += 1
            else:
                abnormal += 1
    body = (f"{day}\n共添加{len(accounts)}个账号，已启用{active}个签到任务\n"
            f"签到成功：{success}\n签到异常：{abnormal}")
    db.execute("INSERT OR IGNORE INTO notices VALUES(?,'daily',NULL,?,'pending',?)",
               ("daily-" + day, now, body))
    db.execute("UPDATE summaries SET state='queued' WHERE day=?", (day,))


async def send(settings, title, body, allowed):
    try:
        async with asyncio.timeout(10):
            return await asyncio.to_thread(bark.deliver, settings, title, body, allowed)
    except TimeoutError:
        return False


async def dispatch(storage, allowed):
    with storage.transaction() as db:
        row = db.execute("""SELECT * FROM notices WHERE state='pending'
                            ORDER BY kind,created,rowid LIMIT 1""").fetchone()
        if not row:
            return False
        cfg = credentials(db, storage.vault)
        db.execute("UPDATE notices SET state='sending' WHERE id=?", (row["id"],))
    title = "AutoSign 签到异常" if row["kind"] == "alert" else "AutoSign 每日简报"
    ok = await send(cfg, title, row["body"], allowed)
    with storage.transaction() as db:
        db.execute("UPDATE notices SET state=? WHERE id=?",
                   ("done" if ok else "unknown", row["id"]))
        if row["run_id"]:
            db.execute("UPDATE runs SET receipt=? WHERE id=?",
                       ("告警已送达" if ok else "告警送达未确认", row["run_id"]))
    return True
