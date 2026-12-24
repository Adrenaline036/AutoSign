import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from browser_fixtures import Script as BaseScript

from autosign.contracts import Problem
from autosign.plugins import baidu_tieba as site
from autosign.registry import validate

LOGIN = (200, {"is_login": 1, "tbs": "FAKE"})
EMPTY = (200, '<table class="forum_table"></table>')
OK = (200, {"no": 0})


def credential(**changes):
    return dict(dict(name="STOKEN", value="offline", domain=".tieba.baidu.com",
                     expires=-1, path="/"), **changes)


class Script(BaseScript):
    def __init__(self, plugin, replies):
        super().__init__(plugin, replies)
        self.context.cookies = AsyncMock(return_value=[credential()])


def listing(*names):
    links = "".join(f'<tr><td><a href="/f?kw={name}">吧</a></td></tr>' for name in names)
    return 200, '<table class="forum_table">' + links + "</table>"


def more(page):
    return 200, page[1] + '<a href="/f/like/mylike?pn=2"><b>下一页</b></a>'


def test_pagination_and_interval():
    first = more(listing("%C3%A8", "A"))
    first = 200, first[1].replace(">吧<", ">猫<", 1)
    ctx = Script(site, [LOGIN, first, listing("A", "B"), OK,
                        (200, {"no": 1, "error": "已经签到"}), OK])
    result = ctx.run()
    assert result.status == "success"
    assert result.forums == (("猫", "success"), ("A", "already_signed"), ("B", "success"))
    assert ctx.events[3] == "mark" and ctx.events.count("mark") == 1
    assert ctx.events[5::2] == [3, 3]
    assert ctx.events[4] == ("POST", "/sign/add", {"kw": "猫", "ie": "utf-8", "tbs": "FAKE"})


@pytest.mark.parametrize("reply,expected", [
    ((200, {"no": 2150040}), "needs_action"),
    ((200, {"no": 0, "error": "请输入验证码"}), "needs_action"),
    ((200, {"error": "用户未登录"}), "needs_action"),
    ((429, {}), "failed"), ((200, {"error": "操作过于频繁"}), "failed"),
    ((200, "unknown"), "uncertain"), (TimeoutError(), "uncertain"),
])
def test_stop(reply, expected):
    ctx = Script(site, [LOGIN, listing("甲", "乙", "丙"), OK, reply, OK])
    result = ctx.run()
    assert result.status == expected and not result.retryable
    assert result.forums == (("甲", "success"), ("乙", expected), ("丙", "skipped"))
    assert ctx.events.count("mark") == 1 and len(ctx.events) == 6


@pytest.mark.parametrize("start", [
    [(200, {"is_login": 0})], [(200, {"is_login": 1})], [(503, "")],
    [LOGIN, EMPTY], [LOGIN, (200, "页面变化")],
    [LOGIN, (200, listing("猫")[1] + "下一页"), (200, listing("猫")[1] + "下一页")],
])
def test_no_submit(start):
    ctx = Script(site, start)
    assert ctx.run().status in ("failed", "needs_action")
    assert not ctx.sent


def test_caps(monkeypatch):
    monkeypatch.setattr(site, "LIMIT", 1)
    assert Script(site, [LOGIN, listing("甲", "乙")]).run().status == "failed"
    monkeypatch.setattr(site, "PAGES", 1)
    assert Script(site, [LOGIN, more(listing("甲"))]).run().status == "failed"


@pytest.mark.parametrize("link", ["?pn=2", "/f/like/mylike?pn=2", "https://tieba.baidu.com/f/like/mylike?pn=2"])
def test_numeric_next_and_terminal_page(link):
    page = 200, listing("甲")[1] + f'<a href="{link}">2</a>'
    ctx = Script(site, [LOGIN, page, listing("乙"), OK, OK])
    assert ctx.run().status == "success"
    assert [e[1] for e in ctx.events if isinstance(e, tuple) and e[0] == "GET"] == [
        "/dc/common/tbs", "/f/like/mylike?pn=1", "/f/like/mylike?pn=2"]


@pytest.mark.parametrize("tail", ["下一页", '<a href="?pn=3">下一页</a>',
                                  '<a href="https://tieba.baidu.com.fake/f/like/mylike?pn=2">下一页</a>',
                                  '<a href="/bad?pn=2">下一页</a>',
                                  '<a href="?pn=2&pn=3">下一页</a>'])
def test_page_drift(tail):
    ctx = Script(site, [LOGIN, (200, listing("甲")[1]+tail)])
    assert ctx.run().reason == "paging"
    assert len(ctx.events) == 2 and not ctx.sent


@pytest.mark.parametrize("last", [EMPTY, (200, "unexpected"), listing("甲"), (500, "unavailable")])
def test_incomplete(last):
    ctx = Script(site, [LOGIN, more(listing("甲")), last])
    assert ctx.run().status == "failed" and not ctx.sent


def test_nested_and_no_extra_page():
    html = """<div class="list forum_table"><div></div><table><tr><th>名称</th></tr>
        <tr><td><a href="/f?kw=%E7%8C%AB"><b>猫</b></a></td></tr>
        <tr></tr><tr><td>共1条</td></tr></table></div><a href="/f?kw=outside">外</a>"""
    ctx = Script(site, [LOGIN, (200, html), (200, {"no": 1101, "error": "重复操作"})])
    result = ctx.run()
    assert result.status == "already_signed" and result.forums == (("猫", "already_signed"),)
    assert [k for k, _ in result.stages] == ["verify", "follows", "submit"]
    assert len(ctx.events) == 4


@pytest.mark.parametrize("name", ["%C3%A8", "bad%2", "%FF", "x&kw=y", "", "%00"])
def test_ambiguous_or_broken_name(name):
    ctx = Script(site, [LOGIN, listing("甲", name)])
    assert ctx.run().reason == "parse" and not ctx.sent


@pytest.mark.parametrize("tail", ["<tr><td>缺少链接</td></tr></table>", "",
                                  '<a href="https://notbaidu.com/f?kw=x">x</a></table>'])
def test_invalid_row_or_truncated_table(tail):
    ctx = Script(site, [LOGIN, (200, listing("甲")[1].removesuffix("</table>")+tail)])
    assert ctx.run().reason == "parse" and not ctx.sent


@pytest.mark.parametrize("status,error,expected", [
    (200, "", "already_signed"), (200, "今日已签到", "already_signed"),
    (200, "签到失败", "failed"), (200, "未签过", "failed"),
    (200, "操作频繁", "failed"), (200, "验证码", "needs_action"),
    (403, "", "needs_action"), (500, "重复操作", "uncertain"),
])
def test_already_signed_conflict(status, error, expected):
    ctx = Script(site, [LOGIN, listing("甲"), (status, {"no": "1101", "error": error})])
    result = ctx.run()
    assert result.status == expected and not result.retryable


@pytest.mark.parametrize("replies,reason", [
    ([(200, {})], "identity"), ([LOGIN, (403, "")], "challenge"),
    ([LOGIN, TimeoutError()], "fetch"), ([LOGIN, listing("甲"), (429, {})], "rate"),
    ([LOGIN, listing("甲"), (200, {"no": 2, "error": "失败"})], "rejected"),
])
def test_reason(replies, reason):
    assert Script(site, replies).run().reason == reason


def test_redirect_and_probe():
    plugin = validate(site)
    assert plugin.login_url == ("https://passport.baidu.com/v2/?login&tpl=tb&u="
                                "https%3A%2F%2Ftieba.baidu.com%2Ff%2Flike%2Fmylike%3Fpn%3D1")
    ctx = Script(site, [LOGIN, more(listing("A"))])
    assert asyncio.run(plugin.verify(ctx)) is True
    ctx.context.cookies.assert_awaited_once_with("https://tieba.baidu.com/f/like/mylike?pn=1")
    assert ctx.events == [("GET", "/dc/common/tbs", None), ("GET", site.FIRST, None)]
    assert not ctx.sent


@pytest.mark.parametrize("path", [
    "//other.invalid", "https://user@tieba.baidu.com/", "/f#x", "/f?u=evil", "/../f",
    "/f?pn=1&u=other", "/f%252F", "/f?pn=1#x", "/f?pn=1&pn=2", "/f@evil", "/f%2F",
])
def test_unsafe_return_path(path):
    meta = dict(site.META, return_path=path)
    with pytest.raises(ValueError):
        validate(SimpleNamespace(META=meta, execute=site.execute, verify=site.verify))


@pytest.mark.parametrize("extra", ["&u=bad", "&u=https%3A%2F%2Fother.invalid", "&u=a&u=b"])
def test_injected_destination(extra):
    meta = dict(site.META, login_url=site.META["login_url"]+extra,
                login_query=site.META["login_query"]+extra)
    with pytest.raises(ValueError):
        validate(SimpleNamespace(META=meta, execute=site.execute, verify=site.verify))


@pytest.mark.parametrize("cookies", [
    [], [credential(value=" ")], [credential(domain=".baidu.com")],
    [credential(domain="passport.baidu.com")], [credential(domain="faketieba.baidu.com")],
    [credential(path="/other")], [credential(expires=1)], [credential(expires=0)],
    [credential(expires=False)], [credential(name="other")],
])
def test_incomplete_session(cookies):
    ctx = Script(site, [LOGIN, EMPTY])
    ctx.context.cookies.return_value = cookies
    result = ctx.run()
    assert (result.status, result.reason) == ("needs_action", "incomplete")
    assert not result.retryable and not ctx.sent and len(ctx.events) == 1
    with pytest.raises(Problem) as err:
        asyncio.run(site.verify(ctx))
    assert err.value.code == "LOGIN_INCOMPLETE"
    assert not ctx.sent and len(ctx.events) == 1
    with pytest.raises(Problem):
        site.check_snapshot(dict(cookies=cookies))


@pytest.mark.parametrize("page,code", [
    (EMPTY, "LOGIN_CHECK_FAILED"), ((500, ""), "LOGIN_CHECK_FAILED"),
    ((200, "页面变化"), "LOGIN_CHECK_FAILED"), (TimeoutError(), "LOGIN_CHECK_FAILED"),
    ((200, "请登录"), "LOGIN_INCOMPLETE"),
])
def test_probe_failures(page, code):
    ctx = Script(site, [LOGIN, page])
    with pytest.raises(Problem) as err:
        asyncio.run(site.verify(ctx))
    assert err.value.code == code and not ctx.sent


def test_valid_persistent_session():
    site.check_snapshot(dict(cookies=[credential(domain="tieba.baidu.com",
                                                 expires=time.time()+500)]))
    ctx = Script(site, [LOGIN, more(listing(*map(str, range(20)))),
                        listing(*map(str, range(20, 32)))])
    assert asyncio.run(site.identity(ctx)) == "FAKE"
    assert len(asyncio.run(site.followed(ctx))) == 32
    assert not ctx.sent
