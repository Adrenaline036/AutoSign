from . import accounts, bark, executions, history, login, notifications, novnc, runtime, security
from .contracts import Problem, keys, require
from .database import Database
from .login_runtime import LoginRuntime
from .registry import discover


class Application:
    def __init__(self, config, *, plugins=None, executor=None, manager=None, clock=runtime.seconds):
        self.config = config
        self.files = security.static_files(config.frontend)
        modules = novnc.assets(config.novnc_dir)
        if modules:
            self.files.update(modules)
            if manager is None:
                manager = LoginRuntime.available(config)
        registry = discover() if plugins is None else plugins
        self.storage = Database(config)
        self.runtime = runtime.Runtime(self.storage, config, registry, executor, manager, clock)

    async def lifespan(self, receive, send):
        try:
            if (await receive())["type"] == "lifespan.startup":
                self.runtime.start()
                await send({"type": "lifespan.startup.complete"})
                await receive()
                await self.runtime.stop()
                await send({"type": "lifespan.shutdown.complete"})
        finally:
            self.storage.close()

    def bootstrap(self):
        rt = self.runtime
        now = rt.clock()
        with self.storage.transaction(read=True) as db:
            rows = accounts.all_accounts(db, now)
            settings = notifications.public(db)
        system = dict(version="AutoSign 1.0.0", uptime=max(0, now - rt.started),
                      jobs=dict(used=len(rt.jobs), limit=runtime.CAPACITY),
                      logins=dict(used=len(rt.sessions.items), limit=login.LIMIT))
        return dict(plugins=[p.public() for p in rt.plugins.values()],
                    accounts=rows, settings=settings, system=system)

    async def socket(self, scope, receive, send):
        try:
            security.check(scope, self.config)
            require(not scope["query_string"])
            match scope["path"].split("/"):
                case ["", "api", "v1", "login-sessions", sid, "vnc"]:
                    await self.runtime.sessions.socket(sid, receive, send)
                case _:
                    raise Problem()
        except Exception:
            try:
                await send({"type": "websocket.close", "code": 1008})
            except (OSError, RuntimeError):
                pass

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.lifespan(receive, send)
        if scope["type"] == "websocket":
            return await self.socket(scope, receive, send)
        try:
            headers = security.check(scope, self.config)
            method = scope["method"]
            path = scope["path"]
            if method == "GET" and path in self.files:
                mime, body = self.files[path]
                return await security.reply(send, body, mime=mime)
            if path == "/healthz" and method == "GET":
                ok = self.runtime.healthy
                return await security.reply(send, {"ok": ok}, 200 if ok else 503)
            require(path.startswith("/api/v1/"), "MISSING", 404)
            query = security.query_dict(scope)
            require(not query or (method == "GET" and path == "/api/v1/executions"))
            data = {} if method == "GET" else await security.payload(receive, headers)
            result = await self.route(method, path[8:].split("/"), data, query)
            return await security.reply(send, result)
        except Problem as exc:
            return await security.reply(send, {"code": exc.code}, exc.status)
        except (KeyError, ValueError, UnicodeError, RecursionError, TimeoutError):
            return await security.reply(send, {"code": "INVALID"}, 400)
        except Exception:
            return await security.reply(send, {"code": "UNAVAILABLE"}, 503)

    async def route(self, method, path, data, query):
        rt = self.runtime
        now = rt.clock()
        match method, path:
            case "GET", ["bootstrap"]:
                return self.bootstrap()
            case "GET", ["executions"]:
                with self.storage.transaction(read=True) as db:
                    return history.history(db, query)
            case "GET", ["executions", key]:
                with self.storage.transaction(read=True) as db:
                    return history.detail(db, key)
            case "POST", ["accounts", key, "login-session"]:
                keys(data)
                return await rt.sessions.open(key, rt.plugins)
            case "POST", ["login-sessions", sid, "activity"]:
                keys(data)
                return rt.sessions.activity(sid)
            case "POST", ["login-sessions", sid, "close"]:
                return await rt.sessions.close(sid, data)
            case "POST", ["settings", "bark", "test"]:
                keys(data)
                with self.storage.transaction(read=True) as db:
                    cfg = notifications.credentials(db, self.storage.vault)
                bark.service(cfg["url"], self.config.bark_origins)
                ok = await notifications.send(cfg, "AutoSign", "连接测试", self.config.bark_origins)
                return {"ok": ok}
        with self.storage.transaction() as db:
            match method, path:
                case "POST", ["accounts"]:
                    return accounts.create(db, rt.plugins, data, now)
                case "PATCH", ["accounts", key]:
                    return accounts.change(db, rt.sessions, key, data, now)
                case "POST", ["accounts", key, "delete"]:
                    return accounts.remove(db, rt.sessions, key, data)
                case "POST", ["accounts", key, "execute"]:
                    keys(data)
                    require(rt.healthy, "UNAVAILABLE", 503)
                    result = executions.manual(db, rt.sessions, key, rt.plugins, rt.executor, now)
                    rt.signal.set()
                    return result
                case "PUT", ["settings", "history-retention"]:
                    cfg = history.retention(db, data)
                    history.cleanup(db, now)
                    return cfg
                case "PUT", ["settings", "bark"]:
                    return notifications.configure(db, self.storage.vault, data,
                                                   self.config.bark_origins)
        raise Problem("MISSING", 404)
