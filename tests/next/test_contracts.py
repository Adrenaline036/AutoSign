"""只读审查入口。使用内存数据库、合成密钥和纯函数，不访问网络。"""

import base64
import json
import os
import sqlite3
import sys
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from autosign import (  # noqa: E402
    accounts,
    contracts,
    database,
    executions,
    history,
    notifications,
    registry,
    schedules,
    security,
)
from autosign.config import Config  # noqa: E402
from autosign.crypto import StartupError, Vault  # noqa: E402


async def invoke(context):
    return None


def plugin():
    return SimpleNamespace(
        META=dict(id="sample", name="站点", domain="unit.invalid",
                  login_url="https://unit.invalid/login", force_direct=True),
        execute=invoke, verify=invoke,
    )


class Contracts(unittest.TestCase):
    def setUp(self):
        self.key = base64.urlsafe_b64encode(os.urandom(32)).decode()
        self.vault = Vault(self.key)
        self.cfg = Config(ROOT, "unused.db", 8877, self.key)
        self.now = 1789030000

    def test_limits(self):
        for base, limit in [("src/autosign", 3500), ("tests/next", 6400)]:
            sizes = [len(p.read_bytes().splitlines()) for p in (ROOT/base).rglob("*.py")]
            if base == "tests/next":
                sizes.extend(len(p.read_bytes().splitlines())
                             for p in (ROOT/"tests").glob("test_*.py"))
                sizes.append(len((ROOT/base/"container/allowlist.txt").read_bytes().splitlines()))
            self.assertTrue(sizes)
            self.assertLessEqual(max(sizes), 500)
            self.assertLessEqual(sum(sizes), limit)

    def test_aad(self):
        a = self.vault.seal("account", "A", "login", "private")
        self.assertEqual(len(a), 12+7+16)
        self.assertNotEqual(a[:12], self.vault.seal("account", "A", "login", "private")[:12])
        self.assertEqual(self.vault.open("account", "A", "login", a), "private")
        for context in [("account", "B", "login"), ("bark", "A", "login"),
                        ("account", "A", "url")]:
            with self.assertRaises(StartupError):
                self.vault.open(*context, a)
        with self.assertRaises(StartupError):
            self.vault.open("account", "A", "login", a[:-1])

    def test_discovery(self):
        self.assertEqual(set(registry.discover()), {"baidu_tieba", "yamibo", "acgrip", "ablesci"})
        with patch.object(Path, "glob", return_value=[]):
            self.assertEqual(registry.discover(), {})
        item = plugin()
        self.assertEqual(registry.validate(item).public()["id"], "sample")
        with self.assertRaises(ValueError):
            item.META["login_url"] = "https://other.invalid/"
            registry.validate(item)
        with self.assertRaises(ValueError):
            item = plugin()
            item.verify = lambda: False
            registry.validate(item)

    def test_login_url(self):
        item = plugin()
        item.META["login_query"] = "mod=logging&action=login"
        item.META["login_hosts"] = ("id.unit.invalid",)
        item.META["login_url"] = "https://id.unit.invalid:443/login?mod=logging&action=login"
        self.assertEqual(registry.validate(item).login_hosts, ("id.unit.invalid",))
        for url in ("http://unit.invalid", "https://unit.invalid:81", "https://a@unit.invalid",
                    "https://unit.invalid#x", "https://unit.invalid?token=abc",
                    "https://id.unit.invalid.evil", "https://unit.invalid/%2f"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                item.META["login_url"] = url
                registry.validate(item)

    def test_names(self):
        self.assertEqual(executions.public_name("小猫", 1), "小猫")
        for raw in ("https://example.org", "token=123", "BDUSS", "<script>", "a"*40):
            self.assertEqual(executions.public_name(raw, 3), "第 3 项")

    def test_inbound(self):
        scope = dict(method="POST", path="/api/v1/accounts", scheme="http",
                     headers=[(b"host", b"127.0.0.1:8877")])
        with self.assertRaises(contracts.Problem):
            security.check(scope, self.cfg)
        scope["headers"].append((b"origin", b"http://127.0.0.1:8877"))
        security.check(scope, self.cfg)
        scope["headers"].append((b"origin", b"null"))
        with self.assertRaises(contracts.Problem):
            security.check(scope, self.cfg)

    def test_date_boundaries(self):
        zone = "America/New_York"
        spring = schedules.wall_time(date(2026, 3, 8), "02:30", zone)
        fall = schedules.wall_time(date(2026, 11, 1), "01:30", zone)
        self.assertEqual(contracts.iso(spring), "2026-03-08T07:30:00+00:00")
        self.assertEqual(contracts.iso(fall), "2026-11-01T05:30:00+00:00")
        a = dict(last_at=spring, login_state="verified", schedule=dict(timezone=zone),
                 last_status="success")
        self.assertEqual(schedules.today(a, spring), "success")
        self.assertIsNone(schedules.today(a, spring+86400))

    def test_plan(self):
        for invalid in [dict(max_retries=True), dict(timezone="../bad"),
                        dict(daily_time="24:00"), dict(jitter_minutes=-2)]:
            with self.assertRaises(contracts.Problem):
                contracts.plan({**schedules.DEFAULT, **invalid})

    def test_run_and_secret_boundary(self):
        sessions = SimpleNamespace(busy=lambda _: False)
        plugins = {"sample": registry.validate(plugin())}
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            for sql in database.DDL:
                db.execute(sql)
            db.execute("INSERT INTO settings(id,bark) VALUES(1,1)")
            for label in ("账号甲", "账号乙"):
                data = dict(label=label, enabled=True, plugin_id="sample")
                a = accounts.create(db, plugins, data, self.now)
                self.assertNotIn("secret", a)
            key = a["id"]
            db.execute("UPDATE accounts SET login_state='verified',secret=?", (b"PRIVATE",))
            run = executions.manual(db, sessions, key, plugins, True, self.now)
            with self.assertRaises(contracts.Problem):
                executions.manual(db, sessions, key, plugins, True, self.now)
            row = executions.claim(db, plugins, self.now)
            self.assertEqual(run["run_id"], row["id"])
            executions.mark(db, row["id"], 1)
            executions.recover(db, self.now, self.vault)
            self.assertIsNone(executions.claim(db, plugins, self.now+10000))
            self.assertEqual(history.detail(db, row["id"])["status"], "uncertain")
            self.assertEqual(history.history(db, {})["total"], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM notices").fetchone()[0], 1)
            self.assertNotIn("PRIVATE", str(accounts.all_accounts(db, self.now)))
            self.assertNotIn("key", notifications.public(db)["bark"])

    def test_delayed_start_after_midnight(self):
        sessions = SimpleNamespace(busy=lambda _: False)
        plugins = {"sample": registry.validate(plugin())}
        cutoff = schedules.wall_time("2026-12-20", "23:55", "UTC")
        due = cutoff + 15*60
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            for sql in database.DDL:
                db.execute(sql)
            db.execute("INSERT INTO settings(id,bark,zone,daily) VALUES(1,1,'UTC','23:55')")
            data = dict(label="跨日账号", enabled=True, plugin_id="sample")
            accounts.create(db, plugins, data, cutoff-3600)
            plan = dict(schedules.DEFAULT, daily_time="23:55", timezone="UTC")
            db.execute("""UPDATE accounts SET login_state='verified',secret=?,schedule=?,
                          last_plan_day='2026-12-19',plan_day='2026-12-20',due_at=?""",
                       (b"TEST", json.dumps(plan), due))
            notifications.daily(db, cutoff)
            self.assertEqual(db.execute("SELECT state FROM summaries").fetchone()[0], "waiting")
            executions.schedule_due(db, sessions, plugins, due)
            r = executions.claim(db, plugins, due)
            self.assertEqual(r["local_day"], "2026-12-20")
            self.assertGreater(r["created"], cutoff)
            executions.finish(db, r["id"], executions.Outcome("success"), due, 1, self.vault)
            for _ in range(2):
                notifications.daily(db, due+60)
            self.assertEqual(db.execute("SELECT state FROM summaries").fetchone()[0], "queued")
            self.assertEqual(db.execute("SELECT body FROM notices").fetchone()[0],
                             "2026-12-20\n共添加1个账号，已启用1个签到任务\n签到成功：1\n签到异常：0")
            self.assertEqual([row[0] for row in db.execute("SELECT id FROM notices")],
                             ["daily-2026-12-20"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
