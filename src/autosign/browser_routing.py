import re
from ipaddress import ip_address
from urllib.parse import unquote, urlsplit


def domain(value):
    name = value.strip().lower().removesuffix(".")
    if len(name) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
        for part in name.split(".")
    ):
        raise ValueError
    return name


def domains(csv):
    return tuple(domain(item) for item in csv.split(",")) if csv else ()


def direct(plugin, rules):
    host = domain(plugin.domain)
    return plugin.force_direct or any(host == rule or host.endswith("." + rule) for rule in rules)


def proxy_options(raw):
    if not raw:
        return None
    if re.search(r"[\s\\?#\x00-\x1f]", raw):
        raise ValueError
    url = urlsplit(raw)
    if url.scheme not in ("http", "https", "socks5") or url.path not in ("", "/"):
        raise ValueError
    if not url.hostname or not url.port:
        raise ValueError
    host = f"[{ip_address(url.hostname)}]" if ":" in url.hostname else domain(url.hostname)
    result = {"server": f"{url.scheme}://{host}:{url.port}"}
    if url.username is not None:
        if not url.username or not url.password or url.scheme == "socks5":
            raise ValueError
        for key in ("username", "password"):
            value = unquote(getattr(url, key), errors="strict")
            if not value.isprintable():
                raise ValueError
            result[key] = value
    return result
