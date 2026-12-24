"""仅在启动时加载入口模块及其静态相对依赖。"""

import posixpath
import re

from .database import regular

IMPORT = re.compile(
    r"""(?:^|[;\n])\s*(?:import\s*(?:\(\s*)?|(?:import|export)\s+[^;'"]+?\bfrom\s*)"""
    r"""['"]([^'"]+)['"]"""
)
MODULE = re.compile(r"(core|vendor)/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_.-]+\.js")


def bundle(root):
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError
    pending = ["core/rfb.js"]
    result = {}
    size = 0
    while pending:
        name = pending.pop()
        key = "/novnc/" + name
        if key in result:
            continue
        if not MODULE.fullmatch(name) or ".." in name:
            raise ValueError
        path = root / name
        for parent in reversed(path.parents):
            if (parent.is_symlink() or parent.resolve() != parent
                    or getattr(parent.lstat(), "st_file_attributes", 0) & 1024):
                raise ValueError
        if not regular(path) or not 0 < path.stat().st_size <= 2_000_000:
            raise ValueError
        data = path.read_bytes()
        size += len(data)
        if len(result) >= 300 or size > 12_000_000:
            raise ValueError
        source = data.decode("utf-8")
        if name == "core/rfb.js" and not re.search(r"\bexport\s+default\b", source):
            raise ValueError
        result[key] = "text/javascript", data
        for spec in IMPORT.findall(source):
            if not spec.startswith(("./", "../")):
                raise ValueError
            pending.append(posixpath.normpath(posixpath.join(posixpath.dirname(name), spec)))
    return result


def assets(root):
    if root is not None:
        try:
            return bundle(root)
        except (OSError, ValueError, RuntimeError):
            pass
    return {}
