"""隔离测试。仅在本机用临时生成的证书提供合成页面，保留测试目录。"""

import base64
import hashlib
import json
import os
import secrets
import shutil
import ssl
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from autosign.app import Application
from autosign.config import Config
from autosign.login_process import Desktop
from autosign.login_runtime import LoginRuntime
from autosign.registry import validate


class Local(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") != "unit.invalid":
            self.send_error(403)
            return
        url = urlsplit(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=UTF-8")
        if url.path == "/login":
            self.send_header("Set-Cookie", "id=SYNTHETIC_PRIVATE; Path=/; HttpOnly; Secure")
        self.end_headers()
        if url.path == "/login":
            self.wfile.write(PAGE.encode())
        elif url.path == "/verify":
            ok = "ok=1" in self.headers.get("Cookie", "")
            self.wfile.write(b"accepted" if ok else b"unknown")
        elif url.path == "/size":
            if url.query.replace("x", "").isdigit():
                print("viewport", url.query, flush=True)
        elif url.path == "/pasted":
            print("Chinese paste confirmed", flush=True)

    def do_POST(self):
        if self.path != "/done" or self.headers.get("Host") != "unit.invalid":
            self.send_error(403)
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"<h1>Offline form accepted</h1>")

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
    pair = folder/(secrets.token_hex(12)+".pem")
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



PAGE = """<!doctype html><meta charset=utf-8><style>
body {margin:0; background:#eefff7; border:4px solid green; box-sizing:border-box; height:100vh}
input, button {font-size:20px; display:block; width:240px; height:48px}
@keyframes float { from { transform:translateY(12px) } to { transform:translateY(0) } }
section {background:linear-gradient(125deg,#63bffa,#ede1fe); position:absolute;
 inset:27% 6% 6%; box-shadow:0 8px 22px #0656; animation:float .6s ease-out; padding:20px}
</style><input autofocus placeholder="离线输入">
<button onclick="document.cookie='ok=1; Secure; path=/';this.innerText='已确认'">模拟确认</button>
<section><form method=post action="/done">
<input autocomplete=username value="offline">
<input type=password autocomplete=current-password value="synthetic">
<button>模拟登录</button></form></section>
<p></p><script>
sessionStorage.test='offline';
function size() {
  const value = innerWidth+'x'+innerHeight;
  document.querySelector('p').innerText=value;
  fetch('/size?'+value)
}
addEventListener('resize',size);size();
document.querySelector('input').oninput = e => {
 if(e.target.value==='AutoSign 中文粘贴') fetch('/pasted')
}
</script>"""


async def verify(site):
    return await site.goto("/verify") == 200 and (await site.body()).strip() == "accepted"


async def execute(site):
    raise RuntimeError


def main():
    meta = dict(id="isolated", name="本机验收", domain="unit.invalid", force_direct=True,
                login_url="https://unit.invalid/login")
    plugin = validate(SimpleNamespace(META=meta, verify=verify, execute=execute))
    config = Config(Path("/work/db"), "autosign019.sqlite", 8000, host="0.0.0.0",
                    private_port=18080, trusted_hosts=os.getenv("AUTOSIGN_TRUSTED_HOSTS", ""),
                    novnc_dir=Path("/opt/novnc"))
    with website(Path("/dev/shm")) as (server, pin):
        class Offline(Desktop):
            def commands(self):
                pref = self.profile / "Default" / "Preferences"
                assert pref.stat().st_mode & 0o777 == 0o600 and pref.stat().st_uid == os.getuid()
                assert pref.stat().st_nlink == 1 and not pref.is_symlink()
                data = json.loads(pref.read_bytes())
                assert data["credentials_enable_service"] is False
                assert data["profile"]["password_manager_enabled"] is False
                x, browser = super().commands()
                rules = f"MAP unit.invalid 127.0.0.1:{server.server_port}, MAP * ~NOTFOUND"
                browser.extend(["--test-type", "--ignore-certificate-errors-spki-list="+pin,
                                "--host-resolver-rules="+rules])
                if os.getenv("TEST_SOFTWARE") == "1":
                    browser.extend(["--disable-gpu", "--disable-gpu-compositing"])
                return x, browser

        manager = LoginRuntime(lambda p: Offline(config, p, shutil.which("Xtigervnc"),
                                                 shutil.which("chromium")))
        app = Application(config, plugins={"isolated": plugin}, manager=manager)
        uvicorn.run(app, host=config.host, port=config.port, access_log=False, proxy_headers=False,
                    ws_max_size=1048576, ws_max_queue=4, ws_per_message_deflate=False,
                    log_level="critical", lifespan="on")


if __name__ == "__main__":
    main()
