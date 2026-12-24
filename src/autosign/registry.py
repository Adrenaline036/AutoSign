import inspect
import re
from dataclasses import dataclass, replace
from importlib import import_module
from pathlib import Path
from urllib.parse import quote, urlsplit

from .browser_routing import domain
from .crypto import StartupError
from .database import regular


@dataclass(frozen=True)
class Plugin:
    id: str
    name: str
    domain: str
    login_url: str
    force_direct: bool
    execute: object
    verify: object
    login_hosts: tuple[str, ...] = ()
    timeout: int = 180
    login_query: str = ""
    return_path: str = ""
    check_snapshot: object = None

    def public(self):
        return dict(id=self.id, name=self.name, domain=self.domain, login_url=self.login_url,
                    force_direct=self.force_direct)


def validate(module):
    plugin = Plugin(**module.META, execute=module.execute, verify=module.verify)
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", plugin.id):
        raise ValueError
    if not 0 < len(plugin.name.strip()) <= 60 or not plugin.name.isprintable():
        raise ValueError
    if not isinstance(plugin.login_hosts, tuple):
        raise ValueError
    hosts = (plugin.domain, *plugin.login_hosts)
    if any(host != domain(host) or "." not in host for host in hosts):
        raise ValueError
    url = urlsplit(plugin.login_url)
    if (url.scheme != "https" or url.hostname not in hosts
            or url.netloc not in (url.hostname, f"{url.hostname}:443")
            or not re.fullmatch(r"https://[a-z0-9.:-]+(?:/[\w./-]*)?(?:\?[a-z=&]+)?",
                                plugin.login_url, re.ASCII)
            or url.query != plugin.login_query
            or not all(re.fullmatch(r"(?:login|tpl=[a-z]+|mod=[a-z]+|action=[a-z]+)", part)
                       for part in url.query.split("&") if url.query)
            or type(plugin.force_direct) is not bool
            or type(plugin.timeout) is not int or not 1 <= plugin.timeout <= 3600):
        raise ValueError
    # 只从站点域名和静态路径生成回跳参数，原登录 URL 禁止自带 u。
    if plugin.return_path != "":
        if (not url.query or not re.fullmatch(
                r"(?:/[a-z0-9_-]+)+(?:\?[a-z]+=[0-9]+)?", plugin.return_path)):
            raise ValueError
        target = "https://" + plugin.domain + plugin.return_path
        suffix = "&u=" + quote(target, safe="")
        plugin = replace(plugin, login_url=plugin.login_url + suffix,
                         login_query=plugin.login_query + suffix)
    if plugin.check_snapshot is not None:
        if inspect.iscoroutinefunction(plugin.check_snapshot):
            raise ValueError
        inspect.signature(plugin.check_snapshot).bind(object())
    for method in (plugin.execute, plugin.verify):
        if not inspect.iscoroutinefunction(method):
            raise ValueError
        inspect.signature(method).bind(object())
    return plugin


def discover(package=__package__ + ".plugins"):
    """可信包启动时发现。每个插件导出 META 和接收浏览器上下文的两个异步函数。"""
    found = {}
    folder = Path(import_module(package).__file__).absolute().parent
    if folder.resolve() != folder:
        raise StartupError("插件目录异常")
    for path in sorted(folder.glob("*.py")):
        if path.name.startswith("_"):
            continue
        try:
            if not regular(path) or not path.stem.isidentifier():
                raise ValueError
            plugin = validate(import_module(f"{package}.{path.stem}"))
            if plugin.id in found:
                raise ValueError
            found[plugin.id] = plugin
        except Exception:
            raise StartupError("站点插件无效或标识重复") from None
    return found
