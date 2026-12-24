import asyncio
import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import API, ORIGIN, post, seed
from starlette.testclient import TestClient

from autosign import bark, executions, notifications
from autosign.app import Application
from autosign.contracts import Problem
from autosign.schedules import wall_time

TOKEN = "SYNTHETIC_DEVICE_12345"


@pytest.fixture
def endpoint():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            size = int(self.headers["Content-Length"])
            self.server.received.append((self.path, json.loads(self.rfile.read(size))))
            self.send_response(self.server.code)
            self.send_header("Location", "/follow")
            self.send_header("Content-Length", str(len(self.server.reply)))
            self.end_headers()
            self.wfile.write(self.server.reply)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.received = []
        server.url = f"http://127.0.0.1:{server.server_port}"
        server.code = 200
        server.reply = b'{"code":200}'
        worker = threading.Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join(3)


def settings(endpoint):
    return dict(enabled=True, url=endpoint.url+"/private-path", key=TOKEN,
                timezone="UTC", daily_time="09:00")


def setup(app, endpoint):
    with app.storage.transaction() as db:
        notifications.configure(db, app.storage.vault, settings(endpoint), (endpoint.url,))


def test_bark_api_and_no_leaks(endpoint, cfg, caplog):
    app = Application(replace(cfg, bark_origins=(endpoint.url,)))
    with TestClient(app, base_url=ORIGIN) as client:
        base = "/settings/bark"
        result = post(client, base, settings(endpoint), method="PUT")
        assert result["configured"] and "url" not in result and "key" not in result
        data = dict(enabled=True, daily_time="21:30", timezone="Asia/Tokyo")
        post(client, base, data, method="PUT")
        assert post(client, base+"/test") == {"ok": True}
        assert endpoint.received[0][0] == "/private-path/push"
        assert endpoint.received[0][1]["device_key"] == TOKEN
        endpoint.reply = json.dumps({"code": 401, "message": TOKEN}).encode()
        assert post(client, base+"/test") == {"ok": False}
        for secret in (TOKEN, "private-path"):
            assert secret not in caplog.text + client.get(API+"/bootstrap").text
            for file in cfg.directory.iterdir():
                if file.suffix != ".lock":
                    assert secret.encode() not in file.read_bytes()


OFFICIAL = "https://api.day.app"


@pytest.mark.parametrize("url", [OFFICIAL, OFFICIAL + "/", "https://API.DAY.APP:443/"])
def test_official_root(url):
    assert bark.service(url, (OFFICIAL,)) == OFFICIAL


@pytest.mark.parametrize("suffix", ["/" + TOKEN, "/push", "/push/", "///", "?key=x", "#x",
                                    "/a/b", "?", "#", "/%2F", "@other.invalid", ".invalid/"])
def test_official_path_denied(suffix):
    with pytest.raises(Problem) as rejected:
        bark.service(OFFICIAL + suffix, (OFFICIAL,))
    assert rejected.value.code == "BARK_URL"


def test_https_official_and_private_proxy():
    for alternate in ["http://api.day.app", "https://api.day.app:444"]:
        with pytest.raises(Problem):
            bark.service(alternate, (alternate,))
    proxy = "https://self.example:8443"
    assert bark.service(proxy + "/bark/v1/", (proxy,)) == proxy + "/bark/v1"


def test_stored_mistake_no_network_or_echo(cfg, caplog, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("旧错误地址不得建立网络连接")

    monkeypatch.setattr(bark.http.client, "HTTPSConnection", forbidden)
    app = Application(cfg)
    base = "/settings/bark"
    mistake = OFFICIAL + "/" + TOKEN
    data = dict(enabled=True, timezone="UTC", daily_time="20:00")
    with TestClient(app, base_url=ORIGIN) as client:
        err = {"code": "BARK_URL"}
        assert post(client, base, dict(data, url=mistake, key=TOKEN), 400, "PUT") == err
        assert not client.get(API+"/bootstrap").json()["settings"]["bark"]["configured"]
        vault = app.storage.vault
        with app.storage.transaction() as db:
            db.execute("UPDATE settings SET url=?,device=?",
                       (vault.seal("bark", "1", "url", mistake),
                        vault.seal("bark", "1", "key", TOKEN)))
        assert post(client, base, data, 400, "PUT") == err
        assert post(client, base+"/test", status=400) == err
        assert not bark.deliver(dict(url=mistake, key=TOKEN), "title", "body", (OFFICIAL,))
        disabled = dict(data, enabled=False)
        assert not post(client, base, disabled, method="PUT")["enabled"]
        fixed = post(client, base, dict(disabled, url=OFFICIAL+"/"), method="PUT")
        assert fixed["configured"] and not fixed["enabled"]
        assert TOKEN not in caplog.text + client.get(API+"/bootstrap").text
        with app.storage.transaction(read=True) as db:
            assert notifications.credentials(db, vault) == dict(url=OFFICIAL, key=TOKEN)


def test_restrict_destinations(endpoint):
    for target in ["https://other.invalid", endpoint.url+"@x", endpoint.url+"/..",
                   endpoint.url+"/?key=x", endpoint.url+"#part"]:
        with pytest.raises(Problem):
            bark.service(target, (endpoint.url,))
    for code, body in [(307, b""), (200, b"x"*20000), (200, b"not json")]:
        endpoint.code = code
        endpoint.reply = body
        assert not bark.deliver(settings(endpoint), "title", "body", (endpoint.url,))
    assert len(endpoint.received) == 3
    assert all(path.endswith("/push") for path, _ in endpoint.received)


def test_final_error_only_once(app, endpoint):
    setup(app, endpoint)
    key = seed(app)
    rt = app.runtime
    now = rt.clock()
    with app.storage.transaction() as db:
        run = executions.manual(db, rt.sessions, key, rt.plugins, rt.executor, now)
        row = executions.claim(db, rt.plugins, now)
        executions.finish(db, row["id"], executions.Outcome("failed", True),
                          now, 20, app.storage.vault)
        assert not db.execute("SELECT 1 FROM notices").fetchone()
        row = executions.claim(db, rt.plugins, now+300)
        executions.finish(db, row["id"], executions.Outcome("needs_action", True),
                          now+300, 30, app.storage.vault)
        executions.recover(db, now+301, app.storage.vault)
        assert db.execute("SELECT run_id FROM notices").fetchone()[0] == run["run_id"]
    assert asyncio.run(notifications.dispatch(app.storage, (endpoint.url,)))
    assert not asyncio.run(notifications.dispatch(app.storage, (endpoint.url,)))
    assert len(endpoint.received) == 1 and "异常" in endpoint.received[0][1]["title"]


def test_daily_waits_for_retry_and_deduplicates(app, endpoint):
    setup(app, endpoint)
    rt = app.runtime
    key = seed(app)
    now = schedules_epoch()
    with app.storage.transaction() as db:
        executions.manual(db, rt.sessions, key, rt.plugins, rt.executor, now-60)
        row = executions.claim(db, rt.plugins, now-60)
        notifications.daily(db, now-60)
        assert not db.execute("SELECT 1 FROM summaries").fetchone()
        notifications.daily(db, now)
        executions.finish(db, row["id"], executions.Outcome("failed", True),
                          now, 10, app.storage.vault)
        notifications.daily(db, now+10)
        assert db.execute("SELECT state FROM summaries").fetchone()[0] == "waiting"
        assert not db.execute("SELECT 1 FROM notices").fetchone()
        retry = executions.claim(db, rt.plugins, now+300)
        assert retry["id"] == row["id"]
        executions.finish(db, row["id"], executions.Outcome("success"),
                          now+301, 30, app.storage.vault)
        db.execute("UPDATE accounts SET due_at=?,plan_day='2026-12-21'", (now+86400,))
        for _ in range(3):
            notifications.daily(db, now+302)
    assert asyncio.run(notifications.dispatch(app.storage, (endpoint.url,)))
    assert not asyncio.run(notifications.dispatch(app.storage, (endpoint.url,)))
    assert len(endpoint.received) == 1
    path, packet = endpoint.received[0]
    assert path == "/private-path/push"
    assert packet == dict(device_key=TOKEN, title="AutoSign 每日简报",
                          body="2026-12-20\n共添加1个账号，已启用1个签到任务\n签到成功：1\n签到异常：0")


def schedules_epoch():
    return wall_time("2026-12-20", "09:00", "UTC")


def result(db, app, key, when, status):
    rt = app.runtime
    run = executions.manual(db, rt.sessions, key, rt.plugins, rt.executor, when)
    row = executions.claim(db, rt.plugins, when)
    assert row["id"] == run["run_id"]
    executions.finish(db, row["id"], executions.Outcome(status), when+1, 1, app.storage.vault)


def check_brief(db, accounts, active, ok, bad, day="2026-12-20"):
    notices = db.execute("SELECT id,body FROM notices WHERE kind='daily'").fetchall()
    assert len(notices) == 1
    assert notices[0]["id"] == "daily-" + day
    assert notices[0]["body"] == (
        f"{day}\n共添加{accounts}个账号，已启用{active}个签到任务\n"
        f"签到成功：{ok}\n签到异常：{bad}")


@pytest.mark.parametrize("case", ["empty", "late", "failed", "disabled", "not_scheduled"])
def test_daily_even_without_success(app, endpoint, case):
    now = schedules_epoch()
    setup(app, endpoint)
    key = seed(app) if case != "empty" else None
    with app.storage.transaction() as db:
        if key:
            plan = json.loads(db.execute("SELECT schedule FROM accounts").fetchone()[0])
            plan.update(daily_time="23:55", enabled=case != "not_scheduled")
            db.execute("UPDATE accounts SET schedule=?,due_at=?,plan_day='2026-12-20'",
                       (json.dumps(plan), now+3600))
            if case != "late":
                result(db, app, key, now-10, "failed")
                if case == "disabled":
                    db.execute("UPDATE accounts SET enabled=0")
        notifications.daily(db, now-1)
        assert not db.execute("SELECT 1 FROM summaries").fetchone()
        notifications.daily(db, now)
        notifications.daily(db, now+1)
        check_brief(db, int(bool(key)), int(case in ("late", "failed")), 0, int(case == "failed"))
        assert db.execute("SELECT state FROM summaries").fetchone()[0] == "queued"


def test_mixed_final_outcomes_one_per_account(app, endpoint):
    now = schedules_epoch()
    setup(app, endpoint)
    a, b, c, d, f = [seed(app, label) for label in "甲乙丙丁戊"]
    with app.storage.transaction() as db:
        db.execute("UPDATE accounts SET due_at=?,plan_day='2026-12-21'", (now+86400,))
        result(db, app, a, now-100, "failed")
        result(db, app, a, now-90, "success")
        result(db, app, b, now-80, "already_signed")
        result(db, app, c, now-70, "needs_action")
        result(db, app, d, now-60, "uncertain")
        result(db, app, f, now-50, "success")
        result(db, app, f, now-40, "failed")
        result(db, app, a, now+10, "failed")
        notifications.daily(db, now+20)
        check_brief(db, 5, 5, 2, 3)
    for _ in range(6):
        assert asyncio.run(notifications.dispatch(app.storage, (endpoint.url,)))
    assert not asyncio.run(notifications.dispatch(app.storage, (endpoint.url,)))
    assert len(endpoint.received) == 6
    alerts = [p for _, p in endpoint.received[:-1]]
    assert all(p["title"] == "AutoSign 签到异常" for p in alerts)
    assert alerts[0]["body"] == "甲 · 隔离站点 · 签到未成功"
    assert endpoint.received[-1][1]["title"] == "AutoSign 每日简报"


def test_account_local_dates_and_cutoff(app, endpoint):
    now = schedules_epoch()
    setup(app, endpoint)
    east, west = seed(app, "东"), seed(app, "西")
    with app.storage.transaction() as db:
        db.execute("UPDATE settings SET zone='Asia/Shanghai', daily='17:00'")
        plan = json.loads(db.execute("SELECT schedule FROM accounts").fetchone()[0])
        plan.update(timezone="America/Los_Angeles", daily_time="23:00")
        db.execute("UPDATE accounts SET schedule=? WHERE id=?", (json.dumps(plan), west))
        db.execute("UPDATE accounts SET due_at=?,plan_day='2026-12-21'", (now+86400,))
        result(db, app, east, now-7200, "failed")
        result(db, app, west, now-7200, "failed")
        notifications.daily(db, now+1)
        check_brief(db, 2, 2, 0, 1)


def test_due_without_login_counts_as_abnormal(app, endpoint):
    now = schedules_epoch()
    setup(app, endpoint)
    seed(app)
    with app.storage.transaction() as db:
        db.execute("""UPDATE accounts SET secret=NULL,login_state='empty',
                   due_at=?,plan_day='2026-12-20'""", (now,))
        executions.schedule_due(db, app.runtime.sessions, app.runtime.plugins, now)
        notifications.daily(db, now)
        check_brief(db, 1, 1, 0, 1)
        assert db.execute("SELECT count(*) FROM notices WHERE kind='alert'").fetchone()[0] == 1


def test_summary_zone_controls_date_and_late_run_does_not_count(app, endpoint):
    now = wall_time("2026-12-21", "00:30", "Asia/Shanghai")
    setup(app, endpoint)
    early, late = seed(app, "早"), seed(app, "晚")
    with app.storage.transaction() as db:
        db.execute("UPDATE settings SET zone='Asia/Shanghai',daily='00:30'")
        plan = json.loads(db.execute("SELECT schedule FROM accounts").fetchone()[0])
        plan.update(timezone="UTC", daily_time="16:31")
        db.execute("UPDATE accounts SET schedule=?,due_at=?,plan_day='2026-12-20'",
                   (json.dumps(plan), now+60))
        result(db, app, early, now, "already_signed")
        executions.schedule_due(db, app.runtime.sessions, app.runtime.plugins, now+60)
        for _ in (early, late):
            row = executions.claim(db, app.runtime.plugins, now+60)
            executions.finish(db, row["id"], executions.Outcome("failed"), now+61, 1,
                              app.storage.vault)
        notifications.daily(db, now+62)
        check_brief(db, 2, 2, 1, 0, day="2026-12-21")


def test_queued_then_needs_action_and_restart(app, endpoint):
    now = schedules_epoch()
    setup(app, endpoint)
    key = seed(app)
    rt = app.runtime
    with app.storage.transaction() as db:
        db.execute("UPDATE accounts SET due_at=?,plan_day='2026-12-21'", (now+86400,))
        executions.manual(db, rt.sessions, key, rt.plugins, rt.executor, now-1)
        notifications.daily(db, now)
        assert not db.execute("SELECT 1 FROM notices").fetchone()
        row = executions.claim(db, rt.plugins, now+30)
        notifications.daily(db, now+31)
        assert not db.execute("SELECT 1 FROM notices").fetchone()
        executions.finish(db, row["id"], executions.Outcome("needs_action"), now+32, 1,
                          app.storage.vault)
        notifications.daily(db, now+33)
        check_brief(db, 1, 1, 0, 1)
    with app.storage.transaction() as db:
        executions.recover(db, now+40, app.storage.vault)
        notifications.daily(db, now+40)
        check_brief(db, 1, 1, 0, 1)


def test_each_day_once_and_no_bark_when_disabled(app, endpoint):
    now = schedules_epoch()
    setup(app, endpoint)
    with app.storage.transaction() as db:
        for delta in (0, 1, 86400, 86401):
            notifications.daily(db, now+delta)
        assert {r[0] for r in db.execute("SELECT id FROM notices")} == {
            "daily-2026-12-20", "daily-2026-12-21"}
        notifications.configure(db, app.storage.vault, dict(settings(endpoint), enabled=False),
                                (endpoint.url,))
        notifications.daily(db, now+172800)
        assert db.execute("SELECT count(*) FROM summaries").fetchone()[0] == 2
    assert not asyncio.run(notifications.dispatch(app.storage, (endpoint.url,)))


def test_do_not_replay_interrupted_delivery(app, endpoint):
    setup(app, endpoint)
    with app.storage.transaction() as db:
        db.execute("INSERT INTO notices VALUES('x','alert',NULL,1,'sending','synthetic')")
        executions.recover(db, app.runtime.clock(), app.storage.vault)
        assert db.execute("SELECT state FROM notices").fetchone()[0] == "unknown"
    assert not asyncio.run(notifications.dispatch(app.storage, (endpoint.url,)))
    assert not endpoint.received


def test_midnight_retry_closes_original_day(app, endpoint):
    now = wall_time("2026-12-20", "23:59", "UTC")
    setup(app, endpoint)
    rt = app.runtime
    seed(app)
    with app.storage.transaction() as db:
        db.execute("UPDATE settings SET daily='23:59'")
        plan = json.loads(db.execute("SELECT schedule FROM accounts").fetchone()[0])
        plan.update(timezone="UTC", daily_time="23:58")
        db.execute("""UPDATE accounts SET schedule=?,due_at=?,plan_day='2026-12-20'""",
                   (json.dumps(plan), now-60))
        executions.schedule_due(db, rt.sessions, rt.plugins, now-60)
        row = executions.claim(db, rt.plugins, now-60)
        executions.finish(db, row["id"], executions.Outcome("failed", True),
                          now-60, 10, app.storage.vault)
        notifications.daily(db, now)
        assert db.execute("SELECT state FROM summaries").fetchone()[0] == "waiting"
        retry = executions.claim(db, rt.plugins, now+240)
        executions.finish(db, retry["id"], executions.Outcome("success"),
                          now+245, 30, app.storage.vault)
        notifications.daily(db, now+245)
        notifications.daily(db, now+246)
        check_brief(db, 1, 1, 1, 0)


def test_delayed_schedule_blocks_early_digest(app, endpoint):
    setup(app, endpoint)
    rt = app.runtime
    seed(app)
    now = schedules_epoch()
    with app.storage.transaction() as db:
        db.execute("UPDATE accounts SET due_at=?,plan_day='2026-12-20'", (now+60,))
        notifications.daily(db, now)
        assert db.execute("SELECT state FROM summaries").fetchone()[0] == "waiting"
        executions.schedule_due(db, rt.sessions, rt.plugins, now+60)
        row = executions.claim(db, rt.plugins, now+60)
        executions.finish(db, row["id"], executions.Outcome("success"),
                          now+61, 10, app.storage.vault)
        notifications.daily(db, now+62)
        check_brief(db, 1, 1, 1, 0)
        assert db.execute("SELECT state FROM summaries").fetchone()[0] == "queued"
