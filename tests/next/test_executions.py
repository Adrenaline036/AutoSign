import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from conftest import API, HEADERS, ORIGIN, seed
from starlette.testclient import TestClient

from autosign import accounts, executions, history, schedules
from autosign.database import Database
from autosign.executions import Outcome


def start(app, key):
    rt = app.runtime
    with app.storage.transaction() as db:
        run = executions.manual(db, rt.sessions, key, rt.plugins, rt.executor, rt.clock())
        row = executions.claim(db, rt.plugins, rt.clock())
        assert row["id"] == run["run_id"]
        return row


def test_conflicts_during_io(app):
    key = seed(app)
    gate = threading.Event()
    running = threading.Event()

    async def pause(job):
        job.before_send()
        running.set()
        await asyncio.to_thread(gate.wait, 5)
        return Outcome("success")

    app.runtime.executor.actions.append(pause)
    with TestClient(app, base_url=ORIGIN) as client:
        url = API+"/accounts/"+key

        def sign():
            return client.post(url+"/execute", json={}, headers=HEADERS)

        try:
            with ThreadPoolExecutor(max_workers=6) as pool:
                replies = list(pool.map(lambda _: sign(), range(6)))
            assert sorted(r.status_code for r in replies) == [200]+[409]*5
            assert running.wait(1)
            assert not app.storage.conn.in_transaction
            assert client.get(API+"/bootstrap").json()["system"]["jobs"]["used"] == 1
            assert client.post(url+"/login-session", json={}, headers=HEADERS).status_code == 409
            assert client.patch(url, json={"enabled": False}, headers=HEADERS).status_code == 409
        finally:
            gate.set()


@pytest.mark.parametrize("sent", [False, True])
def test_reopen_interrupted_attempt(app, cfg, sent):
    key = seed(app)
    row = start(app, key)
    now = app.runtime.clock()
    if sent:
        with app.storage.transaction() as db:
            executions.mark(db, row["id"], 1)
    app.storage.close()
    with closing(Database(cfg)) as store:
        with store.transaction() as db:
            executions.recover(db, now, store.vault)
            executions.recover(db, now, store.vault)
            assert executions.claim(db, app.runtime.plugins, now+299) is None
            if sent:
                assert history.detail(db, row["id"])["status"] == "uncertain"
                assert executions.claim(db, app.runtime.plugins, now+9999) is None
                return
            state = accounts.all_accounts(db, now)[0]["runtime_state"]
            assert state["state"] == "retry" and state["retry"] == 1
    with closing(Database(cfg)) as store:
        with store.transaction() as db:
            executions.recover(db, now+300, store.vault)
            retry = executions.claim(db, app.runtime.plugins, now+300)
            assert (retry["id"], retry["attempt"]) == (row["id"], 2)
            executions.finish(db, row["id"], Outcome("already_signed"), now+302, 100, store.vault)
            detail = history.detail(db, row["id"])
            assert len(detail["attempts"]) == 2
            assert detail["status"] == "already_signed"
            assert history.history(db, {})["total"] == 1


@pytest.mark.parametrize("sent", [True, False])
def test_executor_exception(app, sent):
    key = seed(app)
    rt = app.runtime
    row = start(app, key)

    async def fail(job):
        if sent:
            job.before_send()
        raise TimeoutError("MUST_NOT_SURFACE")

    rt.executor.actions.append(fail)
    asyncio.run(executions.perform(app.storage, row, rt.plugins["isolated"], rt.executor, rt.clock))
    with app.storage.transaction(read=True) as db:
        if sent:
            result = history.detail(db, row["id"])
            assert result["status"] == "uncertain"
            assert "MUST_NOT_SURFACE" not in str(result)
        else:
            assert accounts.all_accounts(db, rt.clock())[0]["runtime_state"]["state"] == "retry"


def test_needs_action_and_retention(app):
    now = app.runtime.clock()
    one, two = seed(app), seed(app, "第二个")
    for key in (one, two):
        for i in range(4):
            run = start(app, key)
            with app.storage.transaction() as db:
                outcome = Outcome("needs_action", retryable=True) if i == 3 else Outcome("success")
                executions.finish(db, run["id"], outcome, now, 5, app.storage.vault)
    with app.storage.transaction() as db:
        assert history.history(db, {"status": "needs_action"})["total"] == 2
        assert len(history.history(db, {"account_id": one, "page_size": "2"})["items"]) == 2
        assert history.history(db, {"plugin_id": "unknown"})["total"] == 0
        history.retention(db, {"limit": 2, "days": 3})
        history.cleanup(db, now)
        assert history.history(db, {})["total"] == 4
        assert history.history(db, {"account_id": two})["total"] == 2
        assert db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 4
        history.cleanup(db, now+4*86400)
        assert history.history(db, {})["total"] == 0
        assert db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 0


def test_jitter_and_local_day(app):
    key = seed(app)
    rt = app.runtime
    now = rt.clock()
    with app.storage.transaction() as db:
        a = accounts.account(db, key)
        due, day = a["due_at"], a["plan_day"]
        update = dict(label="修改名称", enabled=True, schedule=json.loads(a["schedule"]))
        accounts.change(db, rt.sessions, key, update, now)
        assert accounts.account(db, key)["due_at"] == due
        executions.schedule_due(db, rt.sessions, rt.plugins, due-1)
        assert not executions.claim(db, rt.plugins, due-1)
        executions.schedule_due(db, rt.sessions, rt.plugins, due)
        r = executions.claim(db, rt.plugins, due)
        assert r["local_day"] == day
        executions.finish(db, r["id"], Outcome("success"), due, 5, app.storage.vault)
        db.execute("UPDATE accounts SET plan_day=?,due_at=?", (day, due))
        executions.schedule_due(db, rt.sessions, rt.plugins, due)
        assert not executions.claim(db, rt.plugins, due)
        assert accounts.account(db, key)["plan_day"] > day
        assert history.history(db, {})["total"] == 1
        plan = json.loads(a["schedule"])
        _, early = schedules.next_slot(plan, now, draw=lambda a, b: a)
        _, late = schedules.next_slot(plan, now, draw=lambda a, b: b)
        assert late-early == 900


def test_cleanup_does_not_remove_pending(app):
    row = start(app, seed(app))
    with app.storage.transaction() as db:
        history.cleanup(db, app.runtime.clock()+365*86400)
        assert db.execute("SELECT id FROM runs").fetchone()[0] == row["id"]


def test_pruning_preserves_schedule_watermark(app):
    key = seed(app)
    rt = app.runtime
    with app.storage.transaction() as db:
        a = accounts.account(db, key)
        due, day = a["due_at"], a["plan_day"]
        executions.schedule_due(db, rt.sessions, rt.plugins, due)
        r = executions.claim(db, rt.plugins, due)
        executions.finish(db, r["id"], Outcome("success"), due, 5, app.storage.vault)
        history.cleanup(db, due+366*86400)
        assert history.history(db, {})["total"] == 0
        db.execute("UPDATE accounts SET plan_day=?,due_at=?", (day, due))
        executions.schedule_due(db, rt.sessions, rt.plugins, due)
        assert executions.claim(db, rt.plugins, due) is None


def test_missing_plugin_keeps_records_and_does_not_claim(app):
    key = seed(app)
    rt = app.runtime
    with app.storage.transaction() as db:
        a = accounts.account(db, key)
        executions.schedule_due(db, rt.sessions, {}, a["due_at"]+3600)
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
        assert accounts.account(db, key)["due_at"] == a["due_at"]


@pytest.mark.parametrize("reason,summary", [
    ("incomplete", "登录状态不完整，请重新登录并等待跳转到贴吧后保存"),
    ("parse", "未能识别完整的关注列表"), ("fetch", "未能获取关注列表"),
    ("identity", "未能确认登录状态"), ("paging", "关注列表分页异常"),
    ("rate", "请求过于频繁，请稍后再试"), ("private-value", "签到未成功"),
])
def test_safe_summary(app, reason, summary):
    row = start(app, seed(app))
    outcome = Outcome("failed", reason=reason, stages=(("follows", 21), ("private-value", 1)))
    with app.storage.transaction() as db:
        executions.finish(db, row["id"], outcome, app.runtime.clock(), 28, app.storage.vault)
        data = history.detail(db, row["id"])
        stages = [dict(name="读取关注列表", ms=21)]
        assert data["attempts"] == [dict(summary=summary, stages=stages)]
        assert "private-value" not in str(data)
