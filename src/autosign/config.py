import ipaddress
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .browser_routing import domain, domains, proxy_options
from .crypto import StartupError

PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parents[1]
FRONTEND = PACKAGE / "frontend"
if PACKAGE.parent.name == "src" and not FRONTEND.exists():
    FRONTEND = ROOT / "frontend"


def origin(value: str) -> str:
    """标准化协议、主机、端口。仅接受无路径的 ASCII 网源。"""
    if not re.fullmatch(r"https?://(?:[A-Za-z0-9.-]+|\[[0-9a-fA-F:]+\])(?::\d{1,5})?", value):
        raise ValueError
    url = urlsplit(value)
    host = url.hostname
    if not host or not host.strip(".") or url.port == 0:
        raise ValueError
    if ":" in host:
        host = f"[{ipaddress.IPv6Address(host)}]"
    default = 443 if url.scheme == "https" else 80
    port = "" if url.port in (None, default) else f":{url.port}"
    return f"{url.scheme}://{host}{port}"


def trusted_names(value: str) -> frozenset[str]:
    """只允许显式 DNS 名。数字末段可能被浏览器当作 IPv4 地址。"""
    names = set()
    if value:
        for entry in value.split(","):
            host = entry.strip(" ")
            if not host.isascii() or host.endswith("."):
                raise ValueError
            name = domain(host)
            if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", name.rsplit(".", 1)[-1]):
                raise ValueError
            names.add(name)
    return frozenset(names)


@dataclass(frozen=True)
class Config:
    directory: Path
    filename: str
    port: int
    key: str = field(default="", repr=False)
    host: str = "127.0.0.1"
    public_origin: str = ""
    proxy: str = ""
    bark_origins: tuple[str, ...] = ("https://api.day.app",)
    frontend: Path = FRONTEND

    browser_proxy: str = field(default="", repr=False)
    direct_domains: str = ""
    novnc_dir: Path | None = None

    private_port: int = 0
    trusted_hosts: str = ""
    allowed_names: frozenset[str] = field(init=False)

    def __post_init__(self):
        try:
            if self.trusted_hosts and not self.private_port:
                raise ValueError
            object.__setattr__(self, "allowed_names", trusted_names(self.trusted_hosts))
            proxy_options(self.browser_proxy)
            domains(self.direct_domains)
            ip = ipaddress.ip_address(self.host)
            if not 1 <= self.port <= 65535:
                raise ValueError
            if self.proxy:
                ipaddress.ip_address(self.proxy)
                if not self.public_origin:
                    raise ValueError
            if self.private_port:
                if self.private_port != 18080 or self.public_origin or self.proxy:
                    raise ValueError
            elif ip.is_unspecified and not self.public_origin:
                raise ValueError
            if self.public_origin:
                origin(self.public_origin)
            for service in self.bark_origins:
                parsed = urlsplit(origin(service))
                if (parsed.scheme != "https"
                        and not ipaddress.ip_address(parsed.hostname).is_loopback):
                    raise ValueError
        except (ValueError, TypeError):
            raise StartupError("服务端口、地址、可信主机名或来源无效") from None

    @property
    def target(self):
        host = f"[{self.host}]" if ":" in self.host else self.host
        return origin(self.public_origin or f"http://{host}:{self.port}")
