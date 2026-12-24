"""锁定前端通过真实回环 HTTP 和 WebSocket 访问独立后端。"""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import uvicorn
from conftest import ROOT, Driver, Login, sample
from playwright.sync_api import expect, sync_playwright

from autosign.app import Application


def test_command_line(cfg, artifacts):
    env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOSIGN_")}
    env.update(PYTHONPATH=str(ROOT/"src"), AUTOSIGN_MASTER_KEY=cfg.key,
               PYTHONDONTWRITEBYTECODE="1")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    args = [sys.executable, "-B", "-m", "autosign", "--directory", str(cfg.directory),
            "--database", cfg.filename, "--port", str(port)]
    modules = artifacts / "novnc"
    (modules / "core").mkdir(parents=True)
    with (modules / "core/rfb.js").open("xb") as f:
        f.write(b"export default class RFB {}")
    args.extend(["--novnc-dir", str(modules)])
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("SystemRoot", "")
    proc = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for _ in range(100):
            if proc.poll() is not None:
                pytest.fail("服务没有启动")
            client = HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                client.request("GET", "/healthz")
                assert json.loads(client.getresponse().read()) == {"ok": True}
                client.request("GET", "/api/v1/bootstrap")
                result = json.loads(client.getresponse().read())
                sites = {item["name"]: item["domain"] for item in result["plugins"]}
                assert sites == {"百度贴吧": "tieba.baidu.com", "百合会": "bbs.yamibo.com",
                                 "ACGRip": "bbs.acgrip.com", "科研通": "www.ablesci.com"}
                assert result["accounts"] == []
                assert result["system"]["version"] == "AutoSign 1.0.0"
                work = artifacts / "cli"
                work.mkdir()
                verify_browser(f"http://127.0.0.1:{port}", work, 1440, 900, sites)
                print("CLI 127.0.0.1", port, "health and empty bootstrap OK")
                break
            except ConnectionRefusedError:
                time.sleep(0.08)
            finally:
                client.close()
        else:
            pytest.fail("未能读取健康探针")
    finally:
        if proc.poll() is None:
            proc.terminate()
        out, _ = proc.communicate(timeout=8)
        assert cfg.key.encode() not in out
    assert (cfg.directory/cfg.filename).is_file()


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_locked_frontend(cfg, artifacts, width, height):
    work = artifacts / str(width)
    work.mkdir()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        app = Application(replace(cfg, port=port), plugins={"isolated": sample()},
                          executor=Driver(), manager=Login())
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="critical",
                                              proxy_headers=False, lifespan="on"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.03)
            assert server.started
            verify_browser(origin, work, width, height)
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


def verify_browser(origin, work, width, height, sites=None):
    problems = []
    calls = []

    def intercept(route):
        url = urlsplit(route.request.url)
        if url.scheme != "http" or url.netloc != origin.split("//")[1]:
            problems.append("非回环请求")
            return route.abort()
        calls.append((route.request.method, url.path))
        route.continue_()

    with sync_playwright() as playwright:
        binary = Path(playwright.chromium.executable_path)
        dll = binary.with_name("chrome.dll")
        channel = "chromium"
        if sys.platform == "win32" and (not dll.is_file() or not dll.stat().st_size):
            channel = "chrome"
        context = playwright.chromium.launch_persistent_context(
            work/"profile", channel=channel, artifacts_dir=work/"artifacts", headless=True,
            viewport={"width": width, "height": height},
            locale="zh-CN", timezone_id="Asia/Shanghai",
            is_mobile=width < 500, has_touch=width < 500, service_workers="block",
            args=["--disable-gpu-shader-disk-cache", "--disable-background-networking",
                  "--disable-component-update", "--no-first-run", "--incognito"])
        try:
            print("Chromium", context.browser.version, width, height, origin)
            context.route("**/*", intercept)
            page = context.pages[0]
            page.set_default_timeout(7000)
            page.on("pageerror", lambda err: problems.append(err.name))
            page.on("console", lambda msg: problems.append("console")
                    if msg.type == "error" and not (sites and "503" in msg.text)
                    and not (msg.location.get("url") == origin+"/api/v1/settings/bark"
                             and "400" in msg.text) else None)
            page.goto(origin, wait_until="networkidle")
            icon = page.locator('head link[rel="icon"]')
            expect(icon).to_have_attribute("href", "/favicon.svg")
            expect(icon).to_have_attribute("type", "image/svg+xml")
            expect(page.locator("body svg, body img")).to_have_count(0)
            if sites:
                page.get_by_role("button", name="添加账号", exact=True).click()
                choices = page.locator("#drawer select").first
                for site in sites:
                    expect(choices).to_contain_text(site)
                with (work/"sites.png").open("xb") as f:
                    f.write(page.screenshot())
                drawer = page.locator("#drawer")
                drawer.get_by_label("账号名称").fill("本机隔离验证")
                drawer.get_by_role("button", name="添加", exact=True).click()
                with page.expect_response(lambda r: r.url.endswith("/login-session")) as response:
                    page.get_by_role("button", name="去登录").click()
                assert response.value.status == 503
                assert response.value.json() == {"code": "UNAVAILABLE"}
                assert page.request.get(origin+"/healthz").json() == {"ok": True}
                expect(page.locator(".account")).to_be_visible()
                print("Login unavailable, health unaffected")
                assert not problems
                return
            exercise(page, work)
            assert not problems
            assert sum(path.endswith("/execute") for _, path in calls) == 1
            assert any(path.endswith("/bootstrap") for _, path in calls)
            assert any(method == "PATCH" for method, _ in calls)
            assert any("/executions/" in path for _, path in calls)
            print("Add, edit, isolated login API, execute, history, detail OK")
        finally:
            context.close()


def exercise(page, work):
    def snap(name):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not page.locator("#demo-bar").count()
        assert "SYNTHETIC_LOGIN_PRIVATE" not in page.content()
        with (work / (name+".png")).open("xb") as f:
            f.write(page.screenshot(animations="disabled"))

    def click(name, parent=page):
        parent.get_by_role("button", name=name, exact=True).click()

    drawer = page.locator("#drawer")
    expect(page.get_by_text("添加第一个账号")).to_be_visible()
    expect(page.locator("div.empty.box")).to_have_css("padding-top", "56px")
    snap("empty")
    form = page.locator('[data-setting="bark"]')
    expect(page.locator("#capacity")).to_contain_text("AutoSign 1.0.0")
    expect(form.get_by_label("简报时间")).to_be_visible()
    expect(form).to_contain_text("异常时立即单独提醒")
    expect(form).to_contain_text("设备 Key 单独填写")
    with (work/"brief.png").open("xb") as stream:
        stream.write(page.screenshot(full_page=True, animations="disabled"))
    service = form.get_by_label("服务地址")
    device = form.get_by_label("设备 Key")
    service.fill("https://api.day.app/SYNTHETIC_KEY")
    device.fill("SYNTHETIC_KEY")
    with page.expect_response("**/api/v1/settings/bark") as rejected:
        click("保存", form)
    assert rejected.value.status == 400 and rejected.value.json() == {"code": "BARK_URL"}
    expect(form.get_by_role("alert")).to_contain_text("不含设备 Key")
    expect(service).to_have_value("")
    expect(device).to_have_value("")
    assert "SYNTHETIC_KEY" not in page.content()
    with (work/"address.png").open("xb") as stream:
        stream.write(form.screenshot(animations="disabled"))
    service.fill("https://api.day.app/")
    device.fill("SYNTHETIC_KEY")
    with page.expect_response("**/api/v1/settings/bark") as saved:
        click("保存", form)
    assert saved.value.status == 200 and not saved.value.json()["enabled"]
    expect(form.locator('[role="alert"]')).to_have_text("")
    expect(form.get_by_role("alert")).to_be_hidden()
    expect(device).to_have_value("")
    page.evaluate("window.scrollTo(0, 0)")
    click("添加账号")
    drawer.get_by_label("账号名称").fill("隔离账号")
    click("添加", drawer)
    card = page.locator(".account")
    expect(card).to_contain_text("unit.invalid")
    click("编辑账号", card)
    drawer.get_by_label("账号名称").fill("接口验收")
    drawer.get_by_label("每日签到时间").fill("09:25")
    drawer.get_by_label("随机延迟上限").fill("0")
    snap("edit")
    click("保存", drawer)
    expect(card).to_contain_text("接口验收")
    expect(card).to_contain_text("09:25")

    def geometry(state):
        label = card.locator(".login-label." + state)
        expect(label).to_be_visible()
        metrics = label.evaluate("""el => {
          const box = el.closest('.account').getBoundingClientRect()
          const title = el.previousElementSibling.getBoundingClientRect()
          const tag = el.getBoundingClientRect()
          const style = getComputedStyle(el)
          return {height: box.height, offset: tag.top-title.top, gap: tag.left-title.right,
                  padding: parseFloat(style.paddingTop)+parseFloat(style.paddingBottom)}
        }""")
        print("card", page.viewport_size["width"], state, metrics, flush=True)
        snap("card-" + state)
        return metrics

    before = geometry("empty")

    result = page.evaluate("""async () => {
      const request = async (path, data) => {
        const response = await fetch('/api/v1/' + path, {
          method: 'POST', headers: {'Content-Type':'application/json'},
          body: JSON.stringify(data)
        })
        if (!response.ok) throw Error(String(response.status))
        return response.json()
      }
      const key = document.querySelector('.account').dataset.id
      const login = await request('accounts/'+key+'/login-session', {})
      const base = 'login-sessions/'+login.id
      const ws = new WebSocket('ws://'+location.host+'/api/v1/'+base+'/vnc')
      await new Promise((resolve,reject) => {ws.onopen = resolve; ws.onerror = reject})
      await request(base+'/activity', {})
      const saved = await request(base+'/close', {save:true,force_save:false})
      ws.close()
      return saved.verified
    }""")
    assert result
    page.reload()
    expect(card).to_contain_text("已验证")
    after = geometry("verified")
    assert before["padding"] == after["padding"] == 0
    assert before["gap"] > 0 and after["gap"] > 0
    assert abs(before["offset"] - after["offset"]) < 1
    assert abs(before["height"] - after["height"]) < 1
    click("立即签到", card)
    expect(card).to_contain_text("今日已签", timeout=10000)
    expect(card).to_contain_text("下次签到时间")
    expect(page.locator("#toast")).to_be_hidden()
    snap("overview")
    page.get_by_role("link", name="签到记录").click()
    row = page.locator(".record")
    expect(row).to_contain_text("接口验收")
    row.click()
    expect(page.locator("#detail")).to_contain_text("推送回执")
    snap("history")
