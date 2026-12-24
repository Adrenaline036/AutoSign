"""仅操作新建且带本次随机标识的本机验收资源。"""

import base64
import json
import os
import secrets
import socket
import socketserver
import subprocess
import threading
import time
from contextlib import suppress
from http.client import HTTPConnection

from build_context import EVIDENCE, HERE, checked

DOCKER = ["docker", "--context", "desktop-linux"]


def command(*args, data=None, env=None, timeout=60):
    result = subprocess.run([*DOCKER, *args], capture_output=True, input=data, timeout=timeout,
                            env=env)
    if result.returncode:
        raise RuntimeError(args[0], result.returncode, result.stderr.decode(errors="replace")[:300])
    return result.stdout


def write(folder, name, value):
    with checked(folder/name).open("x", encoding="utf8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)


# 运行容器无外部网卡，宿主仅在回环端口转发原始 HTTP 和 WS 字节。
TUNNEL = """
import os,socket,threading
s=socket.create_connection(('127.0.0.1',8000),timeout=3)
s.settimeout(None)
def upstream():
    try:
        while data:=os.read(0,65536):s.sendall(data)
    finally:
        s.shutdown(socket.SHUT_WR)
threading.Thread(target=upstream,daemon=True).start()
while data:=s.recv(65536):
    while data:data=data[os.write(1,data):]
"""


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        with subprocess.Popen([*DOCKER, "exec", "-i", self.server.cid, "python", "-B", "-c",
                               TUNNEL], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, bufsize=0) as proc:
            def forward():
                with suppress(OSError, ValueError):
                    while data := self.request.recv(65536):
                        while data:
                            data = data[proc.stdin.write(data):]
                    proc.stdin.close()

            reader = threading.Thread(target=forward, daemon=True)
            reader.start()
            try:
                with suppress(OSError):
                    while data := proc.stdout.read(65536):
                        self.request.sendall(data)
            finally:
                with suppress(OSError):
                    self.request.shutdown(socket.SHUT_RDWR)
                reader.join(1)


class Candidate:
    def __init__(self, label, mode, rules=()):
        self.rules = tuple(rules)
        if not label.isalnum() or mode not in ("default", "named", "degraded", "synthetic"):
            raise ValueError
        self.mode = mode
        self.image = "autosign:1.0.0-" + label
        self.name = "autosign-100-" + secrets.token_hex(6)
        self.folder = checked(EVIDENCE/label/self.name)
        self.folder.mkdir()
        self.cid = None
        self.key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            self.port = 18080 if mode == "synthetic" else listener.getsockname()[1]
        self.host = f"127.0.0.1:{self.port if mode == 'degraded' else 18080}"
        self.origin = "http://" + self.host
        self.volume = self.name + "-db"
        self.network = "none"
        self.server = None

    def execute(self, script, *args):
        return command("exec", "-i", self.cid, "python", "-B", "-", *args,
                       data=script.encode("utf8")).decode()

    def start(self):
        image_id = command("image", "inspect", self.image, "--format", "{{.Id}}").decode().strip()
        label = "autosign.100=" + self.name
        assert not command("volume", "ls", "--format", "{{.Name}}", "--filter", "name="+self.volume)
        profile = None
        if self.rules:
            from seccomp_profile import policy
            profile, checksum = policy(self.rules)
            write(self.folder, "policy.json", dict(rules=self.rules, sha256=checksum,
                                                   size=profile.stat().st_size))
        command("volume", "create", "--label", label, self.volume)
        options = ["create", "--name", self.name, "--label", label, "--network", self.network,
                   "--restart", "no",
                   "--mount", "type=volume,src="+self.volume+",dst=/work", "--shm-size", "1g",
                   "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--init"]
        if self.mode == "degraded":
            options.extend(["--env", "PUBLIC_ORIGIN="+self.origin, "--env", "AUTOSIGN_MASTER_KEY"])
        if self.mode in ("named", "synthetic"):
            options.extend(["--env", "AUTOSIGN_TRUSTED_HOSTS= Nas-Home, NAS-home,box.example "])
        if profile:
            options.extend(["--security-opt", "seccomp=" + str(profile)])
        if self.mode == "degraded":
            options.extend(["-e", "NOVNC_DIR=/unavailable"])
        if self.mode == "synthetic":
            options.extend(["--add-host", "unit.invalid:127.0.0.1", "--entrypoint", "python"])
        options.append(image_id)
        if self.mode == "synthetic":
            options.extend(["-B", "/home/autosign/synthetic_https.py"])
        self.cid = command(*options, env=dict(os.environ, AUTOSIGN_MASTER_KEY=self.key)) \
            .decode().strip()
        write(self.folder, "resources.json", dict(name=self.name, cid=self.cid, mode=self.mode,
              network=self.network, volume=self.volume, image=image_id, origin=self.origin))
        print(self.name, self.mode, self.origin, flush=True)
        if self.mode == "synthetic":
            command("cp", str(checked(HERE/"synthetic_https.py")),
                    self.cid+":/home/autosign/synthetic_https.py")
        command("start", self.cid)
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", self.port), Relay)
        self.server.daemon_threads = True
        self.server.cid = self.cid
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.wait()

    def wait(self):
        for _ in range(3):
            try:
                if self.get("/healthz") == {"ok": True}:
                    return
            except (OSError, ValueError):
                pass
            time.sleep(0.2)
        raise RuntimeError("健康检查未通过")

    def get(self, path):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=12)
        try:
            conn.request("GET", path, headers={"Host": self.host})
            res = conn.getresponse()
            assert res.status == 200, res.status
            return json.loads(res.read())
        finally:
            conn.close()

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self.cid:
            owner = command("inspect", "--format",
                            '{{index .Config.Labels "autosign.100"}}', self.cid)
            assert owner.decode().strip() == self.name
            command("stop", "--timeout", "12", self.cid)
            running = command("inspect", "--format", "{{.State.Running}}", self.cid)
            assert running.strip() == b"false"
            logs = subprocess.run([*DOCKER, "logs", self.cid], capture_output=True, check=True)
            for value in [self.key.encode(), b"SYNTHETIC_PRIVATE", b"sessionStorage"]:
                assert value not in logs.stdout + logs.stderr
            write(self.folder, "stopped.json", dict(stopped=True, log_check=True))
