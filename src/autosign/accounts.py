import json
import sqlite3
from uuid import uuid4

from .contracts import Problem, boolean, iso, keys, plan, require, text
from .schedules import DEFAULT, next_slot, today


def account(db, key):
    row = db.execute("SELECT * FROM accounts WHERE id=?", (key,)).fetchone()
    require(row, "MISSING", 404)
    return row


def available(db, key, sessions):
    running = db.execute(
        "SELECT 1 FROM runs WHERE account_id=? AND finished IS NULL", (key,)
    ).fetchone()
    require(not running and not sessions.busy(key), "BUSY", 409)


def view(row, now, active=None):
    item = dict(row)
    schedule = json.loads(row["schedule"])
    item["schedule"] = schedule
    status = today(item, now)
    runtime = {"state": "idle"}
    if active:
        runtime = dict(state="running", run_id=active["id"])
        if active["phase"] == "retry":
            runtime.update(state="retry", next_retry_at=iso(active["due_at"]),
                           max_retries=active["max_retries"], retry=active["attempt"])
    last = None
    if row["last_status"]:
        last = dict(status=row["last_status"], at=iso(row["last_at"]))
    return dict(id=row["id"], label=row["label"], enabled=bool(row["enabled"]),
                plugin_id=row["plugin_id"], login_state=row["login_state"],
                today_status=status, runtime_state=runtime, last_result=last,
                schedule=dict(schedule, next_run_at=iso(row["due_at"])))


def all_accounts(db, now):
    pending = {r["account_id"]: r for r in db.execute("SELECT * FROM runs WHERE finished IS NULL")}
    return [view(a, now, pending.get(a["id"]))
            for a in db.execute("SELECT * FROM accounts ORDER BY rowid")]


def create(db, plugins, data, now):
    keys(data, ("plugin_id", "label", "enabled"))
    plugin = text(data["plugin_id"])
    require(plugin in plugins, "MISSING", 404)
    name = text(data["label"], code="NAME")
    key = uuid4().hex
    day, due = next_slot(DEFAULT, now)
    try:
        db.execute("""INSERT INTO accounts
            (id,plugin_id,label,enabled,schedule,plan_day,due_at) VALUES(?,?,?,?,?,?,?)""",
                   (key, plugin, name, boolean(data["enabled"]), json.dumps(DEFAULT), day, due))
    except sqlite3.IntegrityError:
        raise Problem("NAME", 409) from None
    return view(account(db, key), now)


def change(db, sessions, key, data, now):
    row = account(db, key)
    available(db, key, sessions)
    enabled = boolean(data.get("enabled"))
    label = row["label"]
    old = json.loads(row["schedule"])
    schedule = old
    if set(data) != {"enabled"}:
        keys(data, ("label", "enabled", "schedule"))
        label = text(data["label"], code="NAME")
        schedule = plan(data["schedule"])
    day, due = row["plan_day"], row["due_at"]
    if (any(schedule[k] != old[k] for k in ("daily_time", "timezone", "jitter_minutes"))
            or (enabled and not row["enabled"] and due <= now)
            or (schedule["enabled"] and not old["enabled"] and due <= now)):
        day, due = next_slot(schedule, now, after=row['last_plan_day'])
    try:
        db.execute("""UPDATE accounts SET enabled=?,label=?,schedule=?,plan_day=?,due_at=?
                      WHERE id=?""", (enabled, label, json.dumps(schedule), day, due, key))
    except sqlite3.IntegrityError:
        raise Problem("NAME", 409) from None
    return view(account(db, key), now)


def remove(db, sessions, key, data):
    keys(data, ("confirm_label",))
    row = account(db, key)
    available(db, key, sessions)
    require(data["confirm_label"] == row["label"], "NAME")
    db.execute("DELETE FROM accounts WHERE id=?", (key,))
    return {"ok": True}
