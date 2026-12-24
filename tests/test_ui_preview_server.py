"""Exercise the same loopback HTTP contract as the browser, using only synthetic data."""

import importlib.util
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("preview", ROOT / "tools/ui_preview_server.py")
preview = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(preview)
API = "/api/v1/"


class PreviewContract(unittest.TestCase):
    def setUp(self):
        self.server = preview.Preview()
        self.worker = threading.Thread(target=self.server.serve_forever, args=(0.03,), daemon=True)
        self.worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.worker.join, 3)
        self.addCleanup(self.server.shutdown)

    def http(self, path, method="GET", raw=None, headers=None):
        sock = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            sock.request(method, path, raw, headers or {})
            response = sock.getresponse()
            if path == "/favicon.svg":
                self.assertEqual(response.getheader("Content-Type").split(";")[0], "image/svg+xml")
            return response.status, response.read()
        finally:
            sock.close()

    def api(self, path="bootstrap", method="GET", data=None, status=200):
        code, body = self.http(API+path, method, json.dumps(data) if data is not None else None,
                               {"Content-Type": "application/json"})
        self.assertEqual(code, status, path)
        return json.loads(body)

    def test_only_explicit_assets(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        html = self.http("/")[1].decode()
        self.assertIn("仅使用虚拟数据", html)
        self.assertIn("假数据", self.http("/novnc/core/rfb.js")[1].decode())
        icon = (ROOT / "frontend/favicon.svg").read_bytes()
        self.assertEqual(self.http("/favicon.svg"), (200, icon))
        self.assertEqual(self.http("/other.svg")[0], 404)
        for name in preview.FILES:
            self.assertEqual(self.http("/"+name)[0], 200)
        for name in ("/.env", "/local", "/tools/ui_preview_server.py", "/frontend/index.html",
                     "/../README.md", "/%2e%2e/data", "/styles/../index.html", "/js/%2f..%2f"):
            self.assertEqual(self.http(name)[0], 404)
        self.assertEqual(self.http("/", headers={"Host": "unexpected.invalid"})[0], 403)
        self.assertEqual(self.http("/", headers={"Origin": "https://example.invalid"})[0], 403)
        self.assertEqual(self.http(API+"accounts", "POST", "{}")[0], 400)
        self.assertEqual(self.api("unknown", status=404), {"code": "MISSING"})

    def test_empty_add_race_edit_delete(self):
        origin = f"http://127.0.0.1:{self.server.server_port}"
        self.assertEqual(self.http("/_scene", "POST", "scene=empty", {"Origin": origin})[0], 303)
        self.assertEqual(self.api()["accounts"], [])

        def add(n):
            body = json.dumps(dict(label=str(n), plugin_id="ablesci", enabled=True))
            return self.http(API+"accounts", "POST", body, {"Content-Type": "application/json"})[0]

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(sorted(workers.map(add, [1, 2])), [200, 409])
        account, = self.api()["accounts"]
        path = "accounts/" + account["id"]
        self.api(path, "PATCH", {"label": "早安", "enabled": False})
        self.api(path+"/execute", "POST", {}, 400)
        self.api(path+"/delete", "POST", {"confirm_label": "早"}, 400)
        self.api(path+"/delete", "POST", {"confirm_label": "早安"})
        self.assertFalse(self.api()["accounts"])

    def test_login_safety_and_release(self):
        path = "accounts/" + self.api()["accounts"][0]["id"] + "/login-session"
        for mode in ["unknown", "failure", "expired", "disconnect", "verified"]:
            sid = self.api(path, "POST", {})["id"]
            close = "login-sessions/"+sid+"/close"
            self.api("login-sessions/"+sid+"/activity", "POST", {})
            self.api(path, "POST", {}, 409)
            self.assertEqual(self.http("/_screen/"+sid, "POST", json.dumps({"mode": mode}),
                                       {"Content-Type": "application/json"})[0], 200)
            force = {"save": True, "force_save": True}
            if mode == "unknown":
                result = self.api(close, "POST", {"save": True}, 409)
                self.assertEqual(result["code"], "UNVERIFIED")
                self.assertEqual(self.api(close, "POST", force), {"saved": True, "verified": False})
                self.assertEqual(self.api()["accounts"][0]["login_state"], "pending")
            elif mode == "verified":
                self.assertTrue(self.api(close, "POST", {"save": True})["verified"])
            else:
                status = {"failure": 503, "expired": 410, "disconnect": 409}[mode]
                self.api(close, "POST", force, status)
                if mode != "expired":
                    self.assertFalse(self.api(close, "POST", {"save": False})["saved"])
            self.api(close, "POST", force, 410)
        self.assertEqual(self.api()["system"]["logins"]["used"], 0)

    def test_aggregate_history(self):
        a = self.api()["accounts"][0]
        path = "accounts/"+a["id"]
        plan = dict(a["schedule"], daily_time="20:30", jitter_minutes=7)
        patch_data = dict(enabled=True, label="新账号", schedule=plan)
        self.api(path, "PATCH", dict(patch_data, schedule=dict(plan, max_retries=12)), 400)
        self.assertEqual(a, self.api()["accounts"][0])
        result = self.api(path, "PATCH", patch_data)
        self.assertEqual(result["label"], "新账号")
        self.assertEqual(result["schedule"]["jitter_minutes"], 7)
        self.api(path+"/schedule", "PUT", plan, 404)
        run = self.api(path+"/execute", "POST", {})
        self.api(path+"/execute", "POST", {}, 409)
        started = self.server.state.jobs[a["id"]]["started"]
        with patch.object(preview.time, "monotonic", return_value=started+4):
            state = self.api()["accounts"][0]["runtime_state"]
            self.assertEqual((state["run_id"], state["state"]), (run["run_id"], "retry"))
        with patch.object(preview.time, "monotonic", return_value=started+11):
            result = self.api("executions?plugin_id=baidu_tieba&status=success")
        rows = [item for item in result["items"] if item["id"] == run["run_id"]]
        self.assertEqual(len(rows), 1)
        self.assertNotIn("attempts", rows[0])
        detail = self.api("executions/"+run["run_id"])
        self.assertEqual(len(detail["attempts"]), 2)
        self.assertTrue(detail["forums"])
        self.assertTrue(detail["attempts"][0]["stages"])
        self.assertTrue(detail["receipt"])
        self.assertEqual(self.api("executions?page=2&page_size=2")["items"],
                         self.api("executions")["items"][2:4])
        self.assertFalse(self.api("executions?account_id=missing")["items"])
        self.api("executions?page=0", status=400)

    def test_today_in_account_zone(self):
        state = self.server.state
        a = state.accounts[0]
        instant = preview.datetime(2026, 2, 2, 1, tzinfo=preview.UTC)
        a["last_result"] = dict(status="success", at="2026-02-01T23:30:00+00:00")
        with patch.object(preview, "datetime", wraps=preview.datetime) as clock:
            clock.now.side_effect = instant.astimezone
            self.assertEqual(state.today(a), "success")
            a["schedule"]["timezone"] = "UTC"
            self.assertIsNone(state.today(a))
            a["login_state"] = "expired"
            self.assertEqual(state.today(a), "needs_action")

    def test_secrets_and_health(self):
        self.assertEqual(self.http("/healthz"), (200, b'{"ok":true}'))
        self.assertEqual(self.http("/healthz", "POST")[0], 404)
        config = self.api()["settings"]
        self.assertEqual(set(config), {"bark", "history"})
        for path in ("settings/backup", "settings/uptime-kuma"):
            self.api(path, "PUT", {}, 404)
        for path in ("settings/uptime-kuma/test", "backups/run", "backups/check-latest"):
            self.api(path, "POST", {}, 404)
        synthetic = "FAKE_ONLY_998899"
        url = "https://example.invalid/" + synthetic
        result = self.api("settings/bark", "PUT", dict(config["bark"], key=synthetic, url=url))
        self.assertNotIn(synthetic, str(result))
        self.assertTrue(self.api("settings/bark", "PUT", result)["configured"])
        self.assertNotIn(synthetic, str(self.api()))
        self.assertNotIn(synthetic, str(vars(self.server.state)))
        self.assertTrue(self.api("settings/bark/test", "POST", {})["ok"])
        self.api("settings/history-retention", "PUT", {"days": 21, "limit": 33})
        self.assertEqual(self.api()["settings"]["history"]["limit"], 33)
