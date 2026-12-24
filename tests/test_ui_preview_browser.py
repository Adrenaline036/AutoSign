"""Real browser tests. A fresh persistent profile and screenshots are kept per run."""

import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from playwright.sync_api import expect, sync_playwright
from test_ui_preview_server import ROOT, preview


@pytest.fixture(scope="module")
def output():
    base = ROOT / "local/development/evidence/refactor-s1-20261219"
    assert base.resolve() == base
    folder = base / ("chromium-" + uuid4().hex[:12])
    folder.mkdir(parents=True, exist_ok=False)
    print(f"\nEvidence: {folder.name}", flush=True)
    return folder


@pytest.fixture(params=[(1440, 900), (390, 844)], ids=["desktop", "mobile"])
def browser_page(output, request):
    width, height = request.param
    target = output / str(width)
    target.mkdir()
    server = preview.Preview()
    base = f"http://127.0.0.1:{server.server_port}"
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    errors, requests = [], []

    def guard(route):
        url = urlsplit(route.request.url)
        if url.scheme != "http" or url.netloc != base.split("//")[1]:
            errors.append("Non-loopback request")
            return route.abort()
        requests.append((route.request.method, url.path))
        route.continue_()

    try:
        with sync_playwright() as p:
            binary = Path(p.chromium.executable_path)
            channel = "chromium"
            if sys.platform == "win32":
                dll = binary.with_name("chrome.dll")
                if not dll.is_file() or dll.stat().st_size == 0:
                    channel = "chrome"
            context = p.chromium.launch_persistent_context(
                target / "profile", artifacts_dir=target / "artifacts",
                channel=channel, headless=True, locale="zh-CN",
                timezone_id="Asia/Shanghai",
                viewport={"width": width, "height": height}, color_scheme="light",
                is_mobile=width < 500, has_touch=width < 500, service_workers="block",
                args=["--disable-gpu-shader-disk-cache", "--disable-background-networking",
                      "--disable-component-update", "--no-first-run", "--incognito"],
            )
            try:
                print(f"Chromium engine: {channel} {context.browser.version}", flush=True)
                context.route("**/*", guard)
                page = context.pages[0] if context.pages else context.new_page()
                page.set_default_timeout(5500)
                page.on("pageerror", lambda err: errors.append(err.name))
                page.on("console", lambda msg: errors.append("console error")
                        if msg.type == "error"
                        and not msg.text.startswith("Failed to load resource:")
                        else None)
                page.goto(base, wait_until="networkidle")
                yield page, target, requests
                assert not errors
            finally:
                context.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(3)


def check_favicon(page, target):
    link = page.locator('head link[rel="icon"]')
    expect(link).to_have_attribute("href", "/favicon.svg")
    expect(link).to_have_attribute("type", "image/svg+xml")
    tab = page.context.new_page()
    try:
        response = tab.goto(link.evaluate("link => link.href"))
        assert response.status == 200
        assert response.headers["content-type"].split(";")[0] == "image/svg+xml"
        svg = tab.locator("svg")
        for scheme, color in [("light", "rgb(59, 113, 246)"), ("dark", "rgb(91, 147, 255)")]:
            tab.emulate_media(color_scheme=scheme)
            expect(svg.locator("path")).to_have_count(2)
            for path in svg.locator("path").all():
                expect(path).to_have_css("stroke", color)
            with (target / f"favicon-{scheme}.png").open("xb") as shot:
                shot.write(svg.screenshot(omit_background=True))
    finally:
        tab.close()


def test_real_entry(browser_page):
    page, target, requests = browser_page
    page.get_by_role("button", name="浅色").wait_for()
    check_favicon(page, target)
    account = page.locator(".account").first
    drawer = page.locator("#drawer")

    def button(name, parent=page):
        return parent.get_by_role("button", name=name, exact=True)

    def snap(name, full=False):
        expect(page.locator("#demo-bar")).to_be_visible()
        expect(page.locator("svg, img, .landscape, .emblem, .token, .demo-logo")).to_have_count(0)
        expect(page.locator(".themes button")).to_have_text(["跟随系统", "深色", "浅色"])
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name
        page.mouse.move(0, 0)
        page.wait_for_timeout(250)
        file = target / (name + ".png")
        with file.open("xb") as stream:
            stream.write(page.screenshot(full_page=full, animations="disabled"))
        assert file.read_bytes().startswith(b"\x89PNG")

    expect(page.locator(".account")).to_have_count(4)
    other = page.locator(".account").nth(1)
    account.locator("h3").click()
    expect(drawer).to_be_visible()
    assert not drawer.evaluate("el=>el.matches(':modal')")
    page.wait_for_timeout(220)
    if page.viewport_size["width"] == 1440:
        for width in [1140, 1500, 1440]:
            page.set_viewport_size(dict(width=width, height=900))
            edge = drawer.bounding_box()
            assert edge["x"] + edge["width"] == width
            assert other.bounding_box()["x"] + other.bounding_box()["width"] <= edge["x"]
            snap("editor-" + str(width))
    drawer.get_by_label("账号名称").fill("保留我的输入")
    other.locator("h3").click()
    button("继续编辑", drawer).click()
    expect(drawer.get_by_label("账号名称")).to_have_value("保留我的输入")
    other.locator("h3").click()
    button("放弃修改", drawer).click()
    expect(drawer.get_by_label("账号名称")).to_have_value(other.locator("h3").inner_text())
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()
    page.evaluate("scrollTo(0,0)")
    expect(page.get_by_role("progressbar")).to_have_attribute("aria-valuenow", "50")
    expect(page.locator(".daily h1")).to_have_text("今日签到 2 / 4")
    expect(page.locator(".metrics span")).to_have_text(["已完成 2", "待完成 1", "需关注 1"])
    expect(page.locator(".daily")).to_have_css("background-image", "none")
    expect(button("编辑账号", account)).to_have_text("编辑")
    expect(button("删除账号", account)).to_have_text("删除")
    expect(page.locator("nav a")).to_have_text(["今日总览", "签到记录"])
    expect(page.locator("#overview .setting")).to_have_count(2)
    expect(page.locator(".facts .badge")).to_have_text(
        ["今日已签", "今日已签", "需人工处理", "今日未签"])
    expect(page.locator(".facts time")).to_have_count(2)
    expect(page.locator(".account").last.locator(".facts .good")).to_have_count(0)
    expect(account).to_contain_text("签到情况")
    domains = ["tieba.baidu.com", "bbs.yamibo.com", "acg.rip", "www.ablesci.com"]
    expect(page.locator(".identity small")).to_have_text(domains)
    for card in page.locator(".account").all():
        title = card.locator("h3").bounding_box()
        status = card.locator(".login-label").bounding_box()
        assert status["x"] > title["x"] and abs(title["y"] - status["y"]) < 8
        expect(card).to_contain_text("下次签到时间")
        expect(card).not_to_contain_text("当前任务")
        expect(card.locator(".account-head :is(button,input)")).to_have_count(0)
        bar = card.locator(".account-actions")
        tools = bar.locator(".account-tools")
        expect(tools.get_by_role("switch")).to_have_count(1)
        expect(tools.locator("button")).to_have_text(["编辑", "删除"])
        expect(bar.locator(":scope > button")).to_have_text(["去登录", "立即签到"])
        controls = bar.locator("input, button").all()
        boxes = [control.bounding_box() for control in controls]
        frame = bar.bounding_box()
        facts = card.locator(".facts").bounding_box()
        assert frame["y"] >= facts["y"] + facts["height"]
        for box in boxes:
            assert frame["x"] <= box["x"]
            assert box["x"] + box["width"] <= frame["x"] + frame["width"] + 1
            assert box["height"] >= 32
        assert abs(boxes[0]["x"] - frame["x"]) < 1
        assert abs(boxes[-1]["x"] + boxes[-1]["width"] - frame["x"] - frame["width"]) < 1
        mobile = page.viewport_size["width"] == 390
        for i, (prev, next_box) in enumerate(zip(boxes, boxes[1:], strict=False)):
            if mobile and i == 2:
                assert next_box["y"] >= prev["y"] + prev["height"]
            else:
                assert next_box["x"] >= prev["x"] + prev["width"]
                mid = prev["y"] + prev["height"]/2
                assert abs(next_box["y"] + next_box["height"]/2 - mid) < 1
    expect(account.locator(".plan")).to_contain_text("08:30")
    expect(page.locator("#settings select")).to_have_css("padding-right", "34px")
    expect(page.get_by_text("定时设置")).to_have_count(0)
    expect(page.get_by_text("加密备份")).to_have_count(0)
    expect(page.get_by_text("Uptime Kuma")).to_have_count(0)
    left, right = [item.bounding_box() for item in page.locator("#overview .setting").all()]
    if page.viewport_size["width"] == 1440:
        assert left["x"] < right["x"] and left["y"] == right["y"]
    else:
        assert left["y"] < right["y"]
    expect(page.locator("#overview #capacity")).to_contain_text("运行状态")
    expect(page.locator("#overview #settings")).to_be_visible()
    if page.viewport_size["width"] == 1440:
        expect(page.get_by_text("Bark 通知", exact=True)).to_be_in_viewport()
    snap("overview")
    snap("overview-full", True)
    button("深色").click()
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-mode", "dark")
    expect(account).to_be_visible()
    snap("dark", True)
    button("跟随系统").click()
    expect(page.locator("html")).to_have_attribute("data-mode", "light")
    page.emulate_media(color_scheme="dark")
    expect(page.locator("html")).to_have_attribute("data-mode", "dark")
    button("浅色").click()
    expect(page.locator("html")).to_have_attribute("data-mode", "light")
    button("添加账号").click()
    option = drawer.locator('option[value="ablesci"]')
    expect(option).to_contain_text("科研通")
    expect(option).to_have_js_property("disabled", True)
    button("取消").click()
    switch = account.get_by_role("switch")
    switch.click()
    expect(switch).not_to_be_checked()
    expect(account.locator(".plan")).to_have_text("账号已停用")
    expect(button("立即签到", account)).to_be_disabled()
    switch.click()
    expect(button("立即签到", account)).to_be_enabled()
    button("编辑账号", account).click()
    drawer.get_by_role("switch", name="启用定时").click()
    button("保存", drawer).click()
    expect(account.locator(".plan")).to_have_text("未开启定时")
    button("编辑账号", account).click()
    drawer.get_by_role("switch", name="启用定时").click()
    drawer.get_by_label("账号名称").fill("贴吧日常")
    drawer.get_by_label("每日签到时间").fill("09:25")
    drawer.get_by_label("时区").select_option("Asia/Hong_Kong")
    drawer.get_by_label("随机延迟上限").fill("13")
    drawer.get_by_label("最多重试次数").fill("3")
    drawer.get_by_label("重试间隔").fill("8")
    expect(drawer.get_by_label("时区")).to_have_css("appearance", "none")
    snap("schedule")
    mark = len(requests)
    with page.expect_request("**/api/v1/accounts/*") as saved:
        button("保存", drawer).click()
    expect(account).to_contain_text("贴吧日常")
    assert [m for m, _ in requests[mark:] if m != "GET"] == ["PATCH"]
    assert saved.value.post_data_json["schedule"]["enabled"] is True
    expect(account.locator(".plan")).to_contain_text("09:25")
    expect(drawer).not_to_be_visible()
    button("编辑账号", account).click()
    expect(drawer.get_by_label("时区")).to_have_value("Asia/Hong_Kong")
    expect(drawer.get_by_label("最多重试次数")).to_have_value("3")
    expect(drawer.get_by_label("重试间隔")).to_have_value("8")
    expect(drawer.get_by_label("随机延迟上限")).to_have_value("13")
    button("取消", drawer).click()
    button("立即签到", account).click()
    expect(account).to_contain_text("正在执行")
    expect(account).to_contain_text("当前任务")
    expect(account).not_to_contain_text("下次签到时间")
    snap("running")
    page.reload()
    expect(account).to_contain_text("等待第 1/3 次重试", timeout=8000)
    expect(account).to_contain_text("当前任务")
    expect(account).not_to_contain_text("下次签到时间")
    snap("retry")
    expect(account).to_contain_text("下次签到时间", timeout=14000)
    expect(account.locator(".plan")).to_contain_text("09:25")
    expect(account).not_to_contain_text("当前任务")
    snap("restored")
    assert sum(path.endswith("/execute") for _, path in requests) == 1
    assert len(page.context.pages) == 1

    page.get_by_role("link", name="签到记录").click()
    rows = page.locator(".record")
    expect(rows).to_have_count(8)
    expect(button("下一页")).to_have_text("下一页")
    expect(button("上一页")).to_have_text("上一页")
    expect(page.locator("#filters select").first).to_have_css("padding-right", "34px")
    expect(page.locator("#filters select").first).to_contain_text("百度贴吧")
    snap("history")
    snap("history-full", True)
    pane = page.locator("#detail")
    assert not any("/executions/" in path for _, path in requests)
    delayed = []
    pattern = "**/api/v1/executions/*"
    page.route(pattern, lambda route: delayed.append(route), times=1)
    rows.first.click()
    expect(pane).to_contain_text("正在读取")
    page.wait_for_timeout(220)
    expect(pane).to_have_css("position", "fixed")
    box = pane.bounding_box()
    assert abs(box["x"] + box["width"] - page.viewport_size["width"]) < 1
    expect(drawer).to_be_hidden()
    page.mouse.move(70, 355)
    page.mouse.wheel(0, 110)
    page.wait_for_timeout(300)
    assert page.evaluate("window.scrollY") > 0
    rows.nth(2).get_by_text("详情").click()
    expected_label = rows.nth(2).locator("b").inner_text()
    expect(pane.locator("h3").first).to_have_text(expected_label)
    with page.expect_response(delayed[0].request.url):
        delayed[0].continue_()
    page.wait_for_timeout(180)
    expect(pane.locator("h3").first).to_have_text(expected_label)
    expect(rows.nth(2)).to_have_attribute("aria-current", "true")
    expect(page.locator(".record[aria-current]")).to_have_count(1)
    if page.viewport_size["width"] == 1440:
        rect = rows.first.bounding_box()
        assert rect["x"] + rect["width"] < pane.bounding_box()["x"]
    page.keyboard.press("Escape")
    expect(pane).to_be_hidden()
    rows.first.click()
    expect(pane).to_contain_text("推送回执")
    snap("detail")
    button("下一页").click()
    expect(pane).to_be_hidden()
    expect(page.locator(".pager")).to_contain_text("第 2")
    button("上一页").click()
    expect(page.locator(".pager")).to_contain_text("第 1")
    rows.first.click()
    expect(pane).to_be_visible()
    page.locator('[name="plugin_id"]').select_option("baidu_tieba")
    expect(pane).to_be_hidden()
    page.locator('#filters [name="account_id"]').select_option(index=1)
    page.locator('#filters [name="status"]').select_option("success")
    expect(rows.first).to_contain_text("共尝试 2 次")
    rows.first.click()
    for label in ("第 2 次", "毫秒", "成功 2 个，失败 0 个", "推送回执"):
        expect(pane).to_contain_text(label)
    assert "摄影吧" not in pane.inner_text() and "读书吧" not in pane.inner_text()
    snap("forum-totals")

    def mixed(route, results):
        data = route.fetch().json()
        data["forums"] = [dict(name="不可展示", result=item) for item in results]
        data["attempts"][0]["summary"] = "未能获取关注列表"
        route.fulfill(json=data)

    for items, expected in [
        (["成功", "已签", "失败", "需人工处理", "未尝试", "结果不确定", "未确认"],
         "成功 2 个，失败 1 个"),
        (["失败"], "成功 0 个，失败 1 个"), (["未确认"], ""), ([], ""),
    ]:
        button("关闭", pane).click()

        page.route(pattern, lambda route, request, results=items: mixed(route, results), times=1)
        rows.first.click()
        expect(pane).to_contain_text("未能获取关注列表")
        assert "不可展示" not in pane.inner_text()
        assert expected in pane.inner_text() if expected else "个，失败" not in pane.inner_text()
    assert any("/executions/" in path for _, path in requests)
    assert "{" not in pane.inner_text()
    button("关闭", pane).click()
    expect(pane).to_be_hidden()
    for status in preview.STATUS:
        page.locator('#filters [name="plugin_id"]').select_option("")
        with page.expect_response(f"**/executions?*status={status}&*"):
            page.locator('#filters [name="status"]').select_option(status)
        expect(rows.first).to_be_visible()
    button("自动清理设置").click()
    drawer.get_by_label("保留天数").fill("50")
    button("保存", drawer).click()
    expect(drawer).to_be_hidden()

    page.goto(page.url.split("#")[0] + "#settings")
    page.wait_for_url("**/#overview")
    expect(page.get_by_text("Bark 通知", exact=True)).to_be_in_viewport()
    snap("settings")
    snap("settings-full", True)
    bark = page.locator('[data-setting="bark"]')
    bark.locator('[name="key"]').fill("FAKE_FOR_TEST")
    button("保存", bark).click()
    expect(bark.locator('[name="key"]')).to_have_value("")
    with page.expect_request("**/api/v1/settings/bark") as capture:
        button("保存", bark).click()
    assert "key" not in capture.value.post_data_json
    assert "FAKE_FOR_TEST" not in page.content()
    button("发送测试", bark).click()
    expect(page.locator("#toast")).to_have_text("测试成功")
    button("异常场景").click()
    expect(account).to_contain_text("签到失败")
    expect(page.locator(".account").nth(1)).to_contain_text("结果不确定")
    snap("exceptions", True)
    button("体验空库").click()
    expect(page.get_by_text("添加第一个账号")).to_be_visible()
    snap("empty")
    button("添加账号").click()
    drawer.locator('[name="plugin_id"]').select_option("ablesci")
    drawer.get_by_label("账号名称").fill("试用账号")
    button("添加", drawer).click()
    expect(account).to_contain_text("未保存")
    button("去登录", account).click()
    view = page.locator("#workspace")
    expect(view).to_contain_text("仅使用假数据")
    expect(button("完成并保存")).to_be_enabled()
    snap("login")
    page.get_by_text("模拟输入框").click()
    expect(page.locator("#paste, #paste-form")).to_have_count(0)
    page.locator("#viewport").evaluate("""el => {
        const clip = new DataTransfer()
        clip.setData('text/plain','虚拟文字')
        el.dispatchEvent(new ClipboardEvent('paste',{clipboardData:clip,bubbles:true}))
    }""")
    expect(page.locator("#practice output")).to_contain_text("已模拟粘贴")
    button("完成并保存").click()
    expect(button("仍然保存")).to_be_visible()
    snap("unverified")
    button("继续登录").click()
    button("完成并保存").click()
    button("仍然保存").click()
    expect(account).to_contain_text("已保存（待验证）")

    for mode, reason in [("模拟写入失败", "写入失败"), ("模拟过期", "过期"), ("模拟断线", "断开")]:
        button("去登录", account).click()
        expect(button("完成并保存")).to_be_enabled()
        button("完成并保存").click()
        expect(button("仍然保存")).to_be_visible()
        button("继续登录").click()
        with page.expect_response("**/_screen/*"):
            button(mode).click()
        if mode != "模拟断线":
            button("完成并保存").click()
        expect(page.locator("#login-message")).to_contain_text(reason)
        expect(button("仍然保存")).not_to_be_visible()
        expect(button("完成并保存")).to_be_disabled()
        with page.expect_request("**/close") as captured:
            button("放弃返回").click()
        assert captured.value.post_data_json["save"] is False
        expect(account).to_contain_text("待验证")

    button("去登录", account).click()
    button("模拟登录成功").click()
    expect(page.locator("#practice output")).to_contain_text("已模拟登录")
    button("完成并保存").click()
    expect(account).to_contain_text("已验证")
    button("编辑账号", account).click()
    drawer.get_by_label("账号名称").fill("测试 <本机>")
    button("保存", drawer).click()
    expect(account).to_contain_text("测试 <本机>")
    button("删除账号", account).click()
    confirm = button("确认删除")
    expect(confirm).to_be_disabled()
    drawer.get_by_label("确认账号名称").fill("试用")
    expect(confirm).to_be_disabled()
    drawer.get_by_label("确认账号名称").fill("测试 <本机>")
    confirm.click()
    expect(page.get_by_text("添加第一个账号")).to_be_visible()
    assert len(page.context.pages) == 1
