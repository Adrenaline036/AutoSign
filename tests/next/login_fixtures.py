"""隔离测试。仅在本机用临时生成的证书提供合成页面，保留测试目录。"""

import asyncio
import base64
import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import threading
import uuid
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from autosign.login_process import address


def state(value="SYNTHETIC"):
    return json.dumps({"storage_state": {"cookies": [], "origins": []},
                       "sessionStorage": {"https://unit.invalid": {"key": value}}})


class Local(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") != "unit.invalid":
            self.send_error(403)
            return
        self.server.paths.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=UTF-8")
        if self.path == "/login":
            self.send_header("Set-Cookie", "id=offline; Path=/; HttpOnly; Secure")
        self.end_headers()
        if self.path == "/login":
            self.wfile.write(b"""<script>
              localStorage.local="local";
              sessionStorage.key="first";
              addEventListener("storage",()=>{sessionStorage.key="second"})
            </script><body>offline</body>""")
            self.server.ready.set()
        else:
            self.wfile.write(b'<body>test</body>')

    def log_message(self, *args):
        pass


@contextmanager
def website(folder):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "unit.invalid")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(1).not_valid_before(now-timedelta(days=1))
            .not_valid_after(now+timedelta(days=1)).sign(key, hashes.SHA256()))
    pair = folder/"local.pem"
    with pair.open("xb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    pub = key.public_key().public_bytes(serialization.Encoding.DER,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
    pin = base64.b64encode(hashlib.sha256(pub).digest()).decode()
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(pair)
    with ThreadingHTTPServer(("127.0.0.1", 0), Local) as server:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        server.paths = []
        server.ready = threading.Event()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, pin
        finally:
            server.shutdown()
            thread.join(3)


async def chromium_path():
    from playwright.async_api import async_playwright

    async with async_playwright() as driver:
        return driver.chromium.executable_path


SIGNATURES = {
    b"no usable sandbox": "sandbox",
    b"failed to move to new namespace": "namespace",
    b"error while loading shared libraries": "library",
    b"permission denied": "permission",
    b"received signal": "crash",
}
VERSION = re.compile(r"\d{1,4}(?:\.\d{1,6}){3}")


class StartupError(RuntimeError):
    def __init__(self, stage, chrome):
        self.reason, self.stage = chrome.reason, stage
        code = chrome.proc.returncode if chrome.proc else None
        result = f"signal={-code}" if code is not None and code < 0 else f"exit={code}"
        super().__init__(f"chrome {sys.platform} {chrome.source} {chrome.version} {stage} "
                         f"{result} port={bool(chrome.endpoint)} "
                         f"page={chrome.server.ready.is_set()} "
                         f"reason={self.reason}")


def executable(value):
    path = Path(value)
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        raise RuntimeError("Chrome executable unavailable")
    return path


def version(exe):
    if sys.platform == "win32":
        # Windows Chrome --version would open an interactive browser.
        for path in exe.parent.iterdir():
            value = path.stem if path.suffix == ".manifest" else path.name
            if VERSION.fullmatch(value):
                return value
        return "unknown"
    try:
        info = subprocess.run([exe, "--version"], timeout=4, capture_output=True, check=True)
        return VERSION.search(info.stdout[:256].decode("ascii")).group()
    except (OSError, subprocess.SubprocessError, UnicodeError, AttributeError):
        raise RuntimeError("Chrome version unavailable") from None


class Chrome:
    def __init__(self, plugin, folder, server, pin, binary=None):
        self.plugin = plugin
        self.profile = folder / "isolated"
        self.server = server
        self.pin = pin
        self.proc = self.endpoint = self.reader = None
        self.binary = binary
        self.reason = "unknown"
        self.version = "unknown"

    async def drain(self):
        # Only retain a small overlap for split messages. Never print browser output.
        tail = b""
        while chunk := await self.proc.stderr.read(4096):
            data = tail + chunk.lower()
            for token, kind in SIGNATURES.items():
                if token in data and self.reason not in ("sandbox", "namespace"):
                    self.reason = kind
            tail = data[-64:]

    async def start(self):
        if self.binary:
            self.source, path = self.binary
        elif "CHROME_BIN" in os.environ:
            self.source, path = "configured", os.environ["CHROME_BIN"]
        elif sys.platform == "win32":
            self.source = "system"
            path = Path(os.environ["ProgramFiles"])/"Google/Chrome/Application/chrome.exe"
        else:
            self.source, path = "playwright", await chromium_path()
        exe = executable(path)
        self.version = version(exe)
        self.profile.mkdir()
        rules = f"MAP unit.invalid 127.0.0.1:{self.server.server_port}, MAP * ~NOTFOUND"
        args = [exe, "--headless=new", "--no-first-run", "--disable-background-networking",
                "--no-default-browser-check", "--disable-component-update",
                "--no-proxy-server", "--disable-gpu-shader-disk-cache",
                "--host-resolver-rules=" + rules, "--ignore-certificate-errors-spki-list="+self.pin,
                "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
                "--user-data-dir=" + str(self.profile), "--app=" + self.plugin.login_url]
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        except OSError:
            raise StartupError("spawn", self) from None
        self.reader = asyncio.create_task(self.drain())
        try:
            async with asyncio.timeout(12):
                while self.proc.returncode is None:
                    try:
                        _, self.endpoint = address(self.profile)
                        if self.server.ready.is_set():
                            await asyncio.sleep(0.3)
                            if self.proc.returncode is None:
                                return
                    except (ValueError, OSError):
                        pass
                    await asyncio.sleep(0.1)
            await asyncio.wait({self.reader}, timeout=0.5)
            raise StartupError("early-exit", self)
        except TimeoutError:
            raise StartupError("timeout", self) from None

    def alive(self):
        return self.proc.returncode is None and address(self.profile)[1] == self.endpoint

    async def close(self):
        try:
            if self.proc and self.proc.returncode is None and self.endpoint:
                from websockets.asyncio.client import connect

                async with asyncio.timeout(2):
                    async with connect(self.endpoint, proxy=None) as ws:
                        await ws.send('{"id":1,"method":"Browser.close"}')
                    await self.proc.wait()
        finally:
            if self.proc and self.proc.returncode is None:
                self.proc.terminate()
                try:
                    await asyncio.wait_for(self.proc.wait(), 0.7)
                except TimeoutError:
                    self.proc.kill()
                    await self.proc.wait()
            if self.reader:
                done, _ = await asyncio.wait({self.reader}, timeout=0.5)
                if done:
                    self.reader.result()
                else:
                    self.reader.cancel()
                    with suppress(asyncio.CancelledError):
                        await self.reader


def namespace_denial(pid, started):
    # Query only kernel messages for this launch. Never forward audit records.
    match = (r'\bapparmor="DENIED".*\boperation="userns_create".*'
             rf'\bpid={pid}\b')
    try:
        result = subprocess.run(
            ["journalctl", "-k", "-q", "--no-pager", "--since=@" + str(started),
             "--lines=1", "--output=cat", "--grep=" + match],
            capture_output=True, timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return "unavailable"
    if result.returncode:
        return "unconfirmed"
    if re.search(match.encode(), result.stdout):
        return "denied"
    return "unconfirmed"


async def probe(source, path, folder):
    folder.mkdir(parents=True)
    with website(folder) as (server, pin):
        browser = Chrome(SimpleNamespace(login_url="https://unit.invalid/login"),
                         folder, server, pin, (source, path))
        started = int(datetime.now(UTC).timestamp())
        try:
            await browser.start()
            if not browser.alive():
                raise StartupError("lost", browser)
            print(source, browser.version, "ready")
            return "ready"
        except StartupError as exc:
            print(exc)
            if sys.platform == "linux" and browser.proc:
                evidence = await asyncio.to_thread(namespace_denial, browser.proc.pid, started)
                print(source, "apparmor-userns", evidence)
            if exc.stage == "early-exit" and exc.reason in ("sandbox", "namespace"):
                return "sandbox"
            return "failed"
        finally:
            await browser.close()


async def compare(base, cache, system):
    cached = await probe("playwright", cache, base/"playwright")
    installed = await probe("system", system, base/"system")
    if installed != "ready" or cached not in ("ready", "sandbox"):
        raise RuntimeError("Chrome comparison failed")
    return cached == "sandbox"


def diagnose():
    base = Path(os.environ["RUNNER_TEMP"])/("cdp-" + uuid.uuid4().hex)
    system = "/usr/bin/google-chrome"
    flag = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
    if flag.is_file() and os.access(flag, os.R_OK):
        print("apparmor_restrict_unprivileged_userns", flag.read_text().strip() == "1")
    if "CHROME_BIN" in os.environ:
        raise RuntimeError("Unexpected browser override")
    if asyncio.run(compare(base, asyncio.run(chromium_path()), system)):
        with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf8") as out:
            print("CHROME_BIN=" + system, file=out)


if __name__ == "__main__":
    diagnose()
