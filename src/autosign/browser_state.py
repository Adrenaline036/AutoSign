"""登录工作区与执行器共享的加密载荷格式。"""

import json


def allowed(plugin):
    return {"https://" + host for host in (plugin.domain, *plugin.login_hosts)}


def sanitize(plugin, storage, sessions):
    origins = allowed(plugin)
    hosts = (plugin.domain, *plugin.login_hosts)
    # 仅在两个独立授权主机共享同一两段直接父域时保留无前导点的父域记录。
    parents = [h.partition(".")[2] for h in set(hosts) if h.count(".") == 2]
    shared = {p for p in parents if parents.count(p) > 1}
    cookies = []
    for item in storage["cookies"]:
        host = item["domain"].lower()
        if (host in hosts or host in shared
                or (host.startswith(".") and host.count(".") >= 2
                    and any(h == host[1:] or h.endswith(host) for h in hosts))):
            cookies.append(item)
    local = [o for o in storage["origins"] if o["origin"] in origins]
    scoped = {}
    for origin, values in sessions.items():
        if origin in origins:
            if not isinstance(values, dict) or not all(isinstance(v, str) for v in values.values()):
                raise ValueError
            scoped[origin] = values
    return {"storage_state": {"cookies": cookies, "origins": local}, "sessionStorage": scoped}


def decode(plugin, value):
    data = json.loads(value)
    return sanitize(plugin, data["storage_state"], data["sessionStorage"])


async def restore(page, sessions):
    # 只向受信顶层文档注入一次，后续导航沿用站点轮换后的值。
    if sessions:
        await page.add_init_script(
            """(() => {
              if (window !== window.top) return;
              const values = JSON.parse(__STATE__)[location.origin];
              if (values && sessionStorage.length === 0)
                for (const [key, val] of Object.entries(values)) sessionStorage.setItem(key, val);
            })()""".replace("__STATE__", json.dumps(json.dumps(sessions)))
        )


async def read_session(plugin, page):
    return await page.evaluate("""origins => origins.includes(location.origin)
        ? [location.origin, Object.fromEntries(Object.entries(sessionStorage))] : null""",
                               sorted(allowed(plugin)))


def named(items):
    if not isinstance(items, list):
        raise ValueError
    for item in items:
        if type(item["name"]) is not str or type(item["value"]) is not str:
            raise ValueError
    return [item for item in items if item["name"] != ""]


def serialize(plugin, storage, sessions):
    # 只在采集端剔除空键，已保存载荷仍须完整通过 checked。
    if not isinstance(storage["cookies"], list) or not isinstance(storage["origins"], list):
        raise ValueError
    data = sanitize(plugin, storage, sessions)
    store = data["storage_state"]
    store["cookies"] = named(store["cookies"])
    store["origins"] = [dict(o, localStorage=named(o["localStorage"])) for o in store["origins"]]
    for values in data["sessionStorage"].values():
        if not all(isinstance(key, str) for key in values):
            raise ValueError
    data["sessionStorage"] = {origin: {k: v for k, v in values.items() if k != ""}
                              for origin, values in data["sessionStorage"].items()}
    return json.dumps(data, separators=(",", ":"))


async def capture(plugin, page, sessions):
    current = await read_session(plugin, page)
    updated = sessions.copy()
    if current:
        updated[current[0]] = current[1]
    storage = await page.context.storage_state()
    return checked(plugin, serialize(plugin, storage, updated))


class EmptyState(ValueError):
    pass


class OversizedState(ValueError):
    pass


def checked(plugin, state):
    """采集值必须完整、仅包含授权状态，且至少有一个非空值。"""
    if isinstance(state, str) and len(state) > 4_000_000:
        raise OversizedState
    if type(state) is not str or not state:
        raise ValueError
    data = decode(plugin, state)
    if data != json.loads(state):
        raise ValueError
    store = data["storage_state"]
    if not isinstance(store["cookies"], list) or not isinstance(store["origins"], list):
        raise ValueError
    values = list(store["cookies"])
    for origin in store["origins"]:
        if not isinstance(origin["localStorage"], list):
            raise ValueError
        values.extend(origin["localStorage"])
    found = False
    for item in values:
        if not isinstance(item["name"], str) or not item["name"] or type(item["value"]) is not str:
            raise ValueError
        found |= bool(item["value"].strip())
    if not found and not any(k and v.strip() for obj in data["sessionStorage"].values()
                             for k, v in obj.items()):
        raise EmptyState
    return state
