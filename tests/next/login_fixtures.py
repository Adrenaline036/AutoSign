"""隔离测试。仅在本机用临时生成的证书提供合成页面，保留测试目录。"""

import asyncio
import base64
import hashlib
import json
import os
import ssl
import sys
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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


class Chrome:
    def __init__(self, plugin, folder, server, pin):
        self.plugin = plugin
        self.profile = folder / "isolated"
        self.server = server
        self.pin = pin
        self.proc = self.endpoint = None

    async def start(self):
        exe = (str(Path(os.environ["ProgramFiles"])/"Google/Chrome/Application/chrome.exe")
               if sys.platform == "win32" else await chromium_path())
        self.profile.mkdir()
        rules = f"MAP unit.invalid 127.0.0.1:{self.server.server_port}, MAP * ~NOTFOUND"
        args = [exe, "--headless=new", "--no-first-run", "--disable-background-networking",
                "--no-default-browser-check", "--disable-component-update",
                "--no-proxy-server", "--disable-gpu-shader-disk-cache",
                "--host-resolver-rules=" + rules, "--ignore-certificate-errors-spki-list="+self.pin,
                "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
                "--user-data-dir=" + str(self.profile), "--app=" + self.plugin.login_url]
        self.proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        async with asyncio.timeout(12):
            while self.proc.returncode is None:
                try:
                    _, self.endpoint = address(self.profile)
                    if self.server.ready.is_set():
                        await asyncio.sleep(0.3)
                        return
                except (ValueError, OSError):
                    pass
                await asyncio.sleep(0.1)
            raise RuntimeError

    def alive(self):
        return self.proc.returncode is None and address(self.profile)[1] == self.endpoint

    async def close(self):
        if self.proc and self.proc.returncode is None:
            try:
                from websockets.asyncio.client import connect

                async with asyncio.timeout(3):
                    async with connect(self.endpoint, proxy=None) as ws:
                        await ws.send('{"id":1,"method":"Browser.close"}')
                        await self.proc.wait()
            finally:
                if self.proc.returncode is None:
                    self.proc.terminate()
                    await self.proc.wait()
