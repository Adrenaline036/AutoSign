import http.client
import json
import re
import ssl
from urllib.parse import urlsplit

from .config import origin
from .contracts import Problem, require, text

MAX_RESPONSE = 16384


def service(value, allowed):
    value = text(value, 2048, "BARK_URL")
    try:
        url = urlsplit(value)
        source = origin(f"{url.scheme}://{url.netloc}")
        require(source in {origin(item) for item in allowed}, "BARK_URL")
        require("?" not in value and "#" not in value, "BARK_URL")
        if url.hostname == "api.day.app":
            require(source == "https://api.day.app" and url.path in ("", "/"), "BARK_URL")
        path = url.path.rstrip("/")
        require(".." not in path and re.fullmatch(r"(/[a-zA-Z0-9._-]+)*", path), "BARK_URL")
    except (ValueError, UnicodeError):
        raise Problem("BARK_URL") from None
    return source + path


def deliver(settings, title, body, allowed):
    """仅向配置中明确允许的网源发送一次，响应正文不进入业务记录。"""
    conn = None
    try:
        url = urlsplit(service(settings["url"], allowed))
        if url.scheme == "https":
            conn = http.client.HTTPSConnection(url.hostname, url.port, timeout=5,
                                               context=ssl.create_default_context())
        else:
            conn = http.client.HTTPConnection(url.hostname, url.port, timeout=5)
        packet = json.dumps(dict(device_key=settings["key"], title=title, body=body)).encode()
        conn.request("POST", url.path + "/push", packet, {"Content-Type": "application/json"})
        with conn.getresponse() as resp:
            if resp.status != 200 or resp.length is not None and resp.length > MAX_RESPONSE:
                return False
            raw = resp.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                return False
            result = json.loads(raw)
            return (type(result) is dict and type(result.get("code")) is int
                    and result["code"] == 200)
    except (OSError, ValueError, http.client.HTTPException, RecursionError, Problem):
        return False
    finally:
        if conn:
            conn.close()
