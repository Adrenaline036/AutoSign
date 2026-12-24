"""Local, in-memory UI preview. Run with Python 3.11; no AutoSign imports."""

import argparse
import json
import re
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

TOOLS = Path(__file__).resolve().parent
WEB = TOOLS.parent / "frontend"
FILES = {
    "index.html", "favicon.svg", "styles/theme.css", "styles/app.css", "styles/overview.css",
    "styles/panels.css", "styles/login.css", "js/app.js", "js/ui.js", "js/theme.js",
    "js/api.js", "js/views/overview.js", "js/views/settings.js", "js/views/history.js",
    "js/views/login.js",
}
SITES = [
    {"id": "baidu_tieba", "domain": "tieba.baidu.com", "name": "百度贴吧"},
    {"id": "yamibo", "domain": "bbs.yamibo.com", "name": "百合会"},
    {"id": "acgrip", "domain": "acg.rip", "name": "ACGRip"},
    {"id": "ablesci", "domain": "www.ablesci.com", "name": "科研通", "limit": 1, "direct": True},
]
STATUS = {
    "success": "已收到站点签到成功确认",
    "already_signed": "站点确认今日已签到",
    "needs_action": "登录已失效，请重新登录",
    "failed": "页面未能加载，请稍后手动重试",
    "uncertain": "未收到提交结果，请先到站点核对",
}
RIBBON = """
<style>
:root {--site-offset:32px}
#demo-bar {height:32px;display:flex;align-items:center;justify-content:center;
  gap:clamp(5px,2vw,14px);background:var(--soft);color:var(--accent);font-size:12px;
  position:sticky;top:0;z-index:9}
#demo-bar button {font-size:12px;border:none;min-height:28px;background:none;
  padding:0;text-decoration:underline;color:inherit}
body:has(#workspace:not([hidden])) #demo-bar button{display:none}
</style>
<form id="demo-bar" method="post" action="/_scene">
  <b>本机预览 · 仅使用虚拟数据</b>
  <button name="scene" value="empty">体验空库</button>
  <button name="scene" value="issues">异常场景</button>
  <button name="scene" value="full">重置示例</button>
</form>
"""


class ApiError(Exception):
    def __init__(self, code="INVALID", status=400):
        self.code, self.status = code, status


def require(condition, code="INVALID", status=400):
    if not condition:
        raise ApiError(code, status)


def number(data, key, low=1, high=365):
    n = data.get(key)
    require(type(n) is int and low <= n <= high)
    return n


def switch(data):
    require(type(data.get("enabled")) is bool)
    return data["enabled"]


def timing(data):
    zone, at = data["timezone"], data["daily_time"]
    require(isinstance(zone, str) and isinstance(at, str))
    require(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", at))
    now = datetime.now(ZoneInfo(zone))
    hour, minute = map(int, at.split(":"))
    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return {"enabled": switch(data), "timezone": zone, "daily_time": at}, (
        start + timedelta(days=int(start <= now))
    ).isoformat()


def get_item(items, key):
    found = next((row for row in items if row["id"] == key), None)
    require(found, "MISSING", 404)
    return found


def label(data, accounts, current=None):
    name = data.get("label")
    require(isinstance(name, str) and 1 <= len(name.strip()) <= 60, "NAME")
    require(not any(a["label"] == name.strip() and a != current for a in accounts), "NAME")
    return name.strip()


class State:
    def __init__(self, empty=False, issues=False):
        self.start = time.monotonic()
        self.accounts, self.records = [], []
        self.sessions, self.jobs = {}, {}
        self.settings = {
            "bark": dict(enabled=True, configured=True, timezone="Asia/Shanghai",
                         daily_time="21:00"),
            "history": dict(days=90, limit=300),
        }
        if empty:
            self.settings["bark"].update(configured=False, enabled=False)
            return
        for site, name, at in zip(SITES, ["贴吧主账号", "百合会日常", "ACG 收藏", "科研通"],
                                  ["08:30", "09:00", "09:15", "10:00"], strict=True):
            self.add({"plugin_id": site["id"], "label": name, "enabled": True}, at)
        for i in reversed(range(24)):
            account = self.accounts[i % 4]
            if i == 3 and not issues:
                continue
            today = ["success", "already_signed", "needs_action", "success"]
            if issues:
                today = ["failed", "uncertain", "needs_action", "success"]
            state = today[i] if i < 4 else list(STATUS)[i % 5]
            if i == 7:
                state = "already_signed"
            local_now = datetime.now(ZoneInfo("Asia/Shanghai"))
            past = max(local_now.replace(hour=0, minute=0, second=0),
                       local_now - timedelta(minutes=3 + i % 4 * 6)) - timedelta(days=i // 4)
            self.record(account, state, past, 2 if i % 4 == 0 else 1)
        if not issues:
            self.accounts[-1].update(today_status=None, login_state="pending")
        else:
            for account in self.accounts[:2]:
                account["login_state"] = "verified"

    def add(self, data, at="08:00"):
        site = get_item(SITES, data["plugin_id"])
        used = sum(a["plugin_id"] == site["id"] for a in self.accounts)
        require(used < site.get("limit", 1000), "LIMIT", 409)
        plan, upcoming = timing(dict(enabled=True, daily_time=at, timezone="Asia/Shanghai"))
        account = dict(id=uuid4().hex, plugin_id=site["id"], label=label(data, self.accounts),
                       enabled=switch(data), login_state="empty", today_status=None,
                       runtime_state={"state": "idle"}, last_result=None, site=site["name"],
                       schedule=dict(plan, jitter_minutes=15, max_retries=2,
                                     retry_delay_minutes=5, next_run_at=upcoming))
        if at == "08:00":
            self.accounts.insert(0, account)
        else:
            self.accounts.append(account)
        return account

    def record(self, account, status, at, count, run_id=None):
        info = dict(status=status, at=at.isoformat())
        account.update(runtime_state={"state": "idle"}, last_result=info, today_status=status)
        if status == "needs_action":
            account["login_state"] = "expired"
        elif status in {"success", "already_signed"}:
            account["login_state"] = "verified"
        self.records.insert(0, dict(info, id=run_id or uuid4().hex, count=count,
                                   account_id=account["id"], label=account["label"],
                                   site=account["site"], plugin_id=account["plugin_id"],
                                   ms=1340 * count, summary=STATUS[status],
                                   trigger="手动" if run_id else "定时"))

    def tick(self):
        for sid, item in list(self.sessions.items()):
            if item["until"] <= time.time():
                del self.sessions[sid]
        for key, job in list(self.jobs.items()):
            account = get_item(self.accounts, key)
            elapsed = time.monotonic() - job["started"]
            if job["retry"] and 2 <= elapsed < 8:
                account["runtime_state"].update(state="retry", retry=1,
                                                max_retries=account["schedule"]["max_retries"],
                                                next_retry_at=job["next"])
            elif elapsed >= (10 if job["retry"] else 3):
                self.record(account, "success", datetime.now(UTC), 1+int(job["retry"]), job["id"])
                del self.jobs[key]
            else:
                account["runtime_state"] = {"state": "running", "run_id": job["id"]}

    def today(self, a):
        if a["login_state"] in ("expired", "empty"):
            return "needs_action"
        last = a["last_result"]
        zone = ZoneInfo(a["schedule"]["timezone"])
        if last and last["status"] != "needs_action":
            at = datetime.fromisoformat(last["at"]).astimezone(zone)
            if at.date() == datetime.now(zone).date():
                return last["status"]
        return None

    def account_action(self, method, parts, data):
        if method == "POST" and len(parts) == 1:
            return self.add(data)
        require(len(parts) in (2, 3), "MISSING", 404)
        key = parts[1]
        a = get_item(self.accounts, key)
        busy = key in self.jobs or any(s["key"] == key for s in self.sessions.values())
        require(not busy, "BUSY", 409)
        if method == "PATCH" and len(parts) == 2:
            name = label(data, self.accounts, a) if "label" in data else a["label"]
            enabled = switch(data)
            plan = a["schedule"]
            if "schedule" in data:
                s = data["schedule"]
                require(isinstance(s, dict))
                plan, next_run = timing(s)
                plan.update(jitter_minutes=number(s, "jitter_minutes", 0, 180),
                            max_retries=number(s, "max_retries", 0, 5),
                            retry_delay_minutes=number(s, "retry_delay_minutes", 1, 120),
                            next_run_at=next_run)
            a.update(label=name, enabled=enabled, schedule=plan)
            a["today_status"] = self.today(a)
            return a
        require(method == "POST" and len(parts) == 3, "MISSING", 404)
        if parts[2] == "delete":
            require(data.get("confirm_label") == a["label"], "NAME")
            self.accounts.remove(a)
            self.records = [r for r in self.records if r["account_id"] != key]
            return {"ok": True}
        if parts[2] == "execute":
            require(a["enabled"] and a["login_state"] in ("verified", "pending"))
            require(len(self.jobs) < 4, "BUSY", 409)
            run = uuid4().hex
            self.jobs[key] = {"started": time.monotonic(), "id": run,
                              "retry": a["plugin_id"] == "baidu_tieba"
                              and bool(a["schedule"]["max_retries"]),
                              "next": (datetime.now(UTC) + timedelta(seconds=8)).isoformat()}
            a["runtime_state"] = {"run_id": run, "state": "running"}
            return a["runtime_state"]
        require(parts[2] == "login-session", "MISSING", 404)
        require(len(self.sessions) < 2, "BUSY", 409)
        sid = uuid4().hex
        self.sessions[sid] = {"key": key, "mode": "unknown", "until": time.time()+900}
        return dict(id=sid, site_name=a["site"], **self.activity(sid))

    def activity(self, sid):
        session = self.sessions[sid]
        session["until"] = time.time()+900
        return {"expires_at": datetime.fromtimestamp(session["until"], UTC).isoformat()}

    def login(self, sid, action, data):
        require(sid in self.sessions, "SESSION_EXPIRED", 410)
        s = self.sessions[sid]
        if action == "activity":
            return self.activity(sid)
        require(action == "close", "MISSING", 404)
        require(type(data.get("save")) is bool)
        verified = False
        if data["save"]:
            require(s["mode"] != "disconnect", "DISCONNECTED", 409)
            require(s["mode"] != "failure", "SAVE_FAILED", 503)
            verified = s["mode"] == "verified"
            require(verified or data.get("force_save") is True, "UNVERIFIED", 409)
            a = get_item(self.accounts, s["key"])
            a["login_state"] = "verified" if verified else "pending"
        del self.sessions[sid]
        return {"saved": data["save"], "verified": data["save"] and verified}

    def history(self, parts, query):
        if len(parts) == 2:
            r = get_item(self.records, parts[1])
            stages = [{"name": "页面就绪", "ms": 890}, {"name": "核对状态", "ms": 450}]
            attempts = [dict(summary="页面加载超时，尚未提交签到", stages=stages)
                        for _ in range(r["count"] - 1)]
            attempts.append(dict(summary=r["summary"], stages=stages))
            forums = []
            if r["plugin_id"] == "baidu_tieba":
                ok = r["status"] in ("success", "already_signed")
                forums = [{"name": "摄影吧", "result": "成功" if ok else "未确认"},
                          {"name": "读书吧", "result": "已签" if ok else "未尝试"}]
            success = r["status"] in ("success", "already_signed")
            receipt = "计入每日简报" if success else "异常已单报"
            return dict(r, attempts=attempts, forums=forums, receipt=receipt)
        require(len(parts) == 1)
        page, size = int(query.get("page", 1)), int(query.get("page_size", 8))
        require(page > 0 and 1 <= size <= 100)
        rows = [r for r in self.records if all(not query.get(k) or r[k] == query[k]
                for k in ("account_id", "plugin_id", "status"))]
        return {"total": len(rows), "items": rows[(page-1)*size:page*size]}

    def configure(self, key, data):
        if key == "history-retention":
            self.settings["history"] = dict(days=number(data, "days", 1, 3650),
                                             limit=number(data, "limit", 1, 10000))
            return self.settings["history"]
        require(key == "bark", "MISSING", 404)
        cfg = self.settings[key]
        changes, _ = timing(data)
        if data.get("url"):
            require(urlsplit(data["url"]).scheme in ("http", "https")
                    and urlsplit(data["url"]).hostname)
        # Keep presence flags only. No secrets or outbound requests in this process.
        present = all(isinstance(data.get(k), str) and data[k].strip() for k in ("url", "key"))
        require(cfg["configured"] or present, "REQUIRED", 409)
        cfg.update(**changes, configured=True)
        return cfg

    def route(self, method, path, query, data):
        self.tick()
        if path.startswith("/_screen/") and method == "POST":
            sid = path.removeprefix("/_screen/")
            require(sid in self.sessions, "SESSION_EXPIRED", 410)
            mode = data["mode"]
            require(mode in ("verified", "failure", "expired", "disconnect", "unknown"))
            if mode == "expired":
                del self.sessions[sid]
            else:
                self.sessions[sid]["mode"] = mode
            return {"ok": True}
        require(path.startswith("/api/v1/"), "MISSING", 404)
        parts = path[8:].split("/")
        if method == "GET" and parts == ["bootstrap"]:
            system = dict(version="界面预览", uptime=int(time.monotonic()-self.start),
                          jobs=dict(used=len(self.jobs), limit=4),
                          logins=dict(used=len(self.sessions), limit=2))
            for a in self.accounts:
                a["today_status"] = self.today(a)
                s = a["schedule"]
                if datetime.fromisoformat(s["next_run_at"]) <= datetime.now(UTC):
                    _, s["next_run_at"] = timing(s)
            return dict(plugins=SITES, accounts=self.accounts,
                        settings=self.settings, system=system)
        if parts[0] == "accounts":
            return self.account_action(method, parts, data)
        if method == "GET" and parts[0] == "executions":
            return self.history(parts, query)
        if method == "POST" and len(parts) == 3 and parts[0] == "login-sessions":
            return self.login(parts[1], parts[2], data)
        if method == "PUT" and len(parts) == 2 and parts[0] == "settings":
            return self.configure(parts[1], data)
        if method == "POST" and parts == ["settings", "bark", "test"]:
            require(self.settings["bark"]["configured"], "REQUIRED", 409)
            return {"ok": True}
        raise ApiError("MISSING", 404)


class Handler(BaseHTTPRequestHandler):
    timeout = 8

    def log_message(self, *_):
        pass

    def reply(self, code, body, mime="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; "
                         "object-src 'none'; base-uri 'none'")
        if code == 303:
            self.send_header("Location", "/")
        self.end_headers()
        self.wfile.write(body)

    def serve(self):
        try:
            host = "127.0.0.1:" + str(self.server.server_port)
            require(self.headers.get("Host") == host, "INVALID", 403)
            require(self.headers.get("Origin", "http://"+host) == "http://"+host, "INVALID", 403)
            url = urlsplit(self.path)
            require(not url.scheme and not url.netloc)
            path = url.path
            if path == "/healthz":
                require(self.command == "GET", "MISSING", 404)
                return self.reply(200, b'{"ok":true}')
            if self.command == "GET" and not path.startswith("/api/"):
                return self.resource(path)
            data = {}
            if self.command != "GET":
                length = int(self.headers.get("Content-Length", "-1"))
                require(0 <= length <= 16384 and not self.headers.get("Transfer-Encoding"))
                body = self.rfile.read(length)
                if path == "/_scene" and self.command == "POST":
                    require(self.headers.get("Origin") == "http://"+host, "INVALID", 403)
                    require(body in (b"scene=empty", b"scene=full", b"scene=issues"))
                    with self.server.lock:
                        self.server.state = State(body == b"scene=empty", body == b"scene=issues")
                    return self.reply(303, b"")
                require(self.headers.get_content_type() == "application/json")
                data = json.loads(body)
                require(isinstance(data, dict))
            query = {k: v[0] for k, v in parse_qs(url.query, max_num_fields=10).items()}
            with self.server.lock:
                value = self.server.state.route(self.command, path, query, data)
                result = json.dumps(value).encode()
            self.reply(200, result)
        except ApiError as e:
            self.reply(e.status, json.dumps({"code": e.code}).encode())
        except (ValueError, KeyError, TypeError, IndexError, AttributeError,
                RecursionError):
            self.reply(400, b'{"code":"INVALID"}')

    def resource(self, path):
        name = "index.html" if path == "/" else path.removeprefix("/")
        if name == "novnc/core/rfb.js":
            file = TOOLS / "ui_preview_driver.js"
        else:
            require(name in FILES, "MISSING", 404)
            file = WEB / name
        require(file.resolve() == file and file.is_file() and file.stat().st_nlink == 1,
                "MISSING", 404)
        content = file.read_bytes()
        if name == "index.html":
            content = content.replace(b"<body>", b"<body>"+RIBBON.encode())
        mime = {".js": "text/javascript", ".css": "text/css", ".html": "text/html",
                ".svg": "image/svg+xml"}
        self.reply(200, content, mime[file.suffix])

    do_GET = do_POST = do_PATCH = do_PUT = serve


class Preview(ThreadingHTTPServer):
    def __init__(self, port=0, *, empty=False):
        self.state, self.lock = State(empty), Lock()
        super().__init__(("127.0.0.1", port), Handler)

    def handle_error(self, request, client_address):
        # The input can contain sensitive text. Never log request data or traces.
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--empty", action="store_true")
    args = parser.parse_args()
    with Preview(args.port, empty=args.empty) as server:
        print(f"AutoSign preview http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
