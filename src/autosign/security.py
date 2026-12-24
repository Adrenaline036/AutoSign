import asyncio
import json
import re
from ipaddress import IPv4Address, IPv4Network
from urllib.parse import parse_qsl

from .config import origin
from .contracts import Problem, require
from .crypto import StartupError
from .database import regular

ASSETS = (
    "index.html", "favicon.svg", "styles/app.css", "styles/theme.css", "styles/overview.css",
    "styles/panels.css", "styles/login.css", "js/app.js", "js/api.js", "js/theme.js",
    "js/ui.js", "js/views/overview.js", "js/views/history.js", "js/views/settings.js",
    "js/views/login.js",
)
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript",
         ".svg": "image/svg+xml"}
MAX_BODY = 16384


def static_files(root):
    """启动时只读加载白名单，后续 HTTP 请求不接触文件系统。"""
    files = {}
    for name in ASSETS:
        path = root / name
        if not regular(path) or path.stat().st_size > 1024 * 1024:
            raise StartupError("前端文件缺失或路径异常")
        files["/" + name] = TYPES[path.suffix], path.read_bytes()
    files["/"] = files["/index.html"]
    return files


def unique(items):
    result = {}
    for key, value in items:
        require(key not in result)
        result[key] = value
    return result


PRIVATE = tuple(map(IPv4Network, (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
)))


def private_origin(host, config):
    name, _, port = host.partition(":")
    require(port == str(config.private_port), "INVALID", 403)
    if name not in config.allowed_names:
        address = IPv4Address(name)
        require(name == str(address) and any(address in net for net in PRIVATE), "INVALID", 403)
    return "http://" + host


def check(scope, config):
    values = {}
    important = {b"host", b"origin", b"x-forwarded-host", b"x-forwarded-proto",
                 b"content-length", b"content-type", b"transfer-encoding", b"forwarded"}
    for key, raw in scope["headers"]:
        key = key.lower()
        if config.private_port and key.startswith(b"x-forwarded-"):
            raise Problem("INVALID", 403)
        if key in important:
            require(key not in values, "INVALID", 403)
            values[key] = raw.decode("latin-1")
    host = values.get(b"host")
    require(host and b"forwarded" not in values, "INVALID", 403)
    scheme = {"ws": "http", "wss": "https"}.get(scope["scheme"], scope["scheme"])
    forward = b"x-forwarded-proto" in values or b"x-forwarded-host" in values
    if forward:
        peer = scope.get("client")
        require(config.proxy and peer and peer[0] == config.proxy, "INVALID", 403)
        require(b"x-forwarded-proto" in values and b"x-forwarded-host" in values,
                "INVALID", 403)
        scheme = values[b"x-forwarded-proto"]
        forwarded = values[b"x-forwarded-host"]
        require(host in (forwarded, f"{config.host}:{config.port}"), "INVALID", 403)
        host = forwarded
    try:
        if config.private_port:
            require(scheme == "http", "INVALID", 403)
            expected = private_origin(host, config)
        else:
            expected = config.target
            require(origin(f"{scheme}://{host}") == expected, "INVALID", 403)
        if scope.get("method") != "GET" or b"origin" in values:
            sent = values.get(b"origin", "")
            require((sent if config.private_port else origin(sent)) == expected, "INVALID", 403)
    except ValueError:
        raise Problem("INVALID", 403) from None
    path = scope["path"]
    require(scope.get("raw_path", path.encode()) == path.encode(), "MISSING", 404)
    require(re.fullmatch(r"/[a-zA-Z0-9_./-]*", path) and "//" not in path
            and ".." not in path, "MISSING", 404)
    return values


def query_dict(scope):
    raw = scope["query_string"]
    require(len(raw) <= 2048, "INVALID", 413)
    return unique(parse_qsl(raw.decode(), keep_blank_values=True, max_num_fields=10))


def invalid_number(_):
    raise Problem()


async def payload(receive, values):
    require(re.fullmatch(r"application/json(?:\s*;\s*charset=utf-8)?",
                         values.get(b"content-type", "").lower()), "INVALID", 415)
    length = values.get(b"content-length")
    if length is not None:
        require(length.isascii() and length.isdigit() and b"transfer-encoding" not in values)
        require(int(length) <= MAX_BODY, "INVALID", 413)
    data = bytearray()
    async with asyncio.timeout(10):
        while True:
            event = await receive()
            require(event["type"] == "http.request")
            data.extend(event.get("body", b""))
            require(len(data) <= MAX_BODY, "INVALID", 413)
            if not event.get("more_body"):
                break
    require(length is None or int(length) == len(data))
    obj = json.loads(data.decode(), object_pairs_hook=unique, parse_constant=invalid_number)
    require(type(obj) is dict)
    return obj


async def reply(send, body, status=200, mime="application/json"):
    if not isinstance(body, bytes):
        body = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
    headers = [
        (b"content-type", (mime + "; charset=utf-8").encode()),
        (b"content-length", str(len(body)).encode()),
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"no-referrer"),
        (b"content-security-policy", b"default-src 'self'; style-src 'self' 'unsafe-inline'; "
         b"img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"),
    ]
    await send(dict(type="http.response.start", status=status, headers=headers))
    await send(dict(type="http.response.body", body=body))
