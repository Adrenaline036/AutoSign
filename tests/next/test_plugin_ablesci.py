import asyncio

import pytest
from browser_fixtures import Script

from autosign.plugins import ablesci as site


@pytest.mark.parametrize("data,result", [
    ({"code": 0, "msg": "签到成功，积分上限5000"}, "success"),
    ({"code": 1, "msg": "签到失败，您今天已于09:33签到"}, "already_signed"),
    ({"code": 0, "msg": "今日已签到"}, "already_signed"),
    ({"code": 0, "msg": "已满5000分"}, "uncertain"),
    ({"code": 0, "data": {"points": 5000}}, "uncertain"),
    ({"code": 0, "msg": "签到成功，但需安全验证"}, "needs_action"),
    ({"code": 0, "msg": "请先登录"}, "needs_action"),
    ({"code": 1, "msg": "签到成功"}, "uncertain"),
    ({"code": 0, "msg": "签到成功", "message": "错误"}, "uncertain"),
    ({"code": 0, "msg": "昨天签到成功"}, "uncertain"),
    ({"code": False, "msg": "签到成功"}, "uncertain"),
    ({"code": 0, "msg": "未能签到成功"}, "uncertain"),
    ({"code": 0, "msg": "积分余额5000，签到成功可加分"}, "uncertain"),
    ({}, "uncertain"), ("", "uncertain"), ("<html>签到成功</html>", "uncertain"),
])
def test_evidence(data, result):
    ctx = Script(site, [(200, data)], [(200, "账号")])
    outcome = ctx.run()
    assert outcome.status == result and not outcome.retryable
    assert ctx.events == ["/", "mark", ("GET", "/user/sign", None)]


@pytest.mark.parametrize("logged,text", [(False, ""), (True, "请登录"), (True, "验证码")])
def test_identity(logged, text):
    ctx = Script(site, pages=[(200, text)], logged=logged)
    assert ctx.run().status == "needs_action" and ctx.events == ["/"]


def test_read_only():
    ctx = Script(site, pages=[(200, "已登录")])
    assert asyncio.run(site.verify(ctx)) and ctx.events == ["/"]
    assert site.META["force_direct"]
    ctx = Script(site, [(302, "签到成功")], [(200, "账号")])
    assert ctx.run().status == "uncertain" and len(ctx.events) == 3


@pytest.mark.parametrize("status,text,logged,expected", [
    (200, "首页 登录 注册 /site/login 退出", True, True),
    (200, "请登录查看全部内容", True, True),
    (200, "首页 登录 注册", False, False),
    (200, "登录失效", True, False),
    (200, "请完成安全验证", True, False),
    (401, "会员", True, False), (403, "会员", True, False),
    (404, "会员", True, False), (503, "会员", True, False),
])
def test_home(status, text, logged, expected):
    ctx = Script(site, pages=[(status, text)], logged=logged)
    assert asyncio.run(site.verify(ctx)) is expected
    assert ctx.events == ["/"] and not ctx.sent
