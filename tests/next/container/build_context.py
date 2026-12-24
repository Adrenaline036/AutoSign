"""仅复制已列明的普通文件，逐项记录候选上下文。"""

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).absolute().parent
ROOT = HERE.parents[2]
EVIDENCE = ROOT / "local/development/evidence/container"


def checked(path):
    if path.resolve() != path or not path.is_relative_to(ROOT):
        raise ValueError(path)
    for part in (path, *path.parents):
        if part.is_symlink() or (part.exists() and
                                 getattr(part.lstat(), "st_file_attributes", 0) & 1024):
            raise ValueError(path)
    return path


def inventory():
    files = checked(HERE / "allowlist.txt").read_text(encoding="utf8").splitlines()
    if sorted(set(files)) != files:
        raise ValueError
    for name in files:
        path = ROOT/name
        if ".." in path.parts or path.relative_to(ROOT).as_posix() != name:
            raise ValueError
        if not (name.startswith("src/autosign/") and name.endswith(".py")
                or name == "frontend/favicon.svg"
                or name.startswith("frontend/") and path.suffix in (".js", ".css", ".html")
                or name in ("Dockerfile", "LICENSE", "docker-entrypoint.sh",
                            "requirements.docker.lock")):
            raise ValueError(name)
        if not checked(path).is_file() or path.stat().st_nlink != 1:
            raise ValueError(name)
        yield name, path.read_bytes()


def build_context(label):
    if not label.isalnum():
        raise ValueError
    target = checked(EVIDENCE/label/"context")
    files = list(inventory())
    target.mkdir(parents=True)
    hashes = {}
    for name, data in files:
        dest = checked(target/name)
        dest.parent.mkdir(exist_ok=True, parents=True)
        with dest.open("xb") as stream:
            stream.write(data)
        if dest.read_bytes() != data:
            raise ValueError(name)
        hashes[name] = hashlib.sha256(data).hexdigest()
    with (target.parent/"context.json").open("x", encoding="utf8") as stream:
        json.dump(hashes, stream, indent=2)
    return target


if __name__ == "__main__":
    print(build_context(sys.argv[1]))
