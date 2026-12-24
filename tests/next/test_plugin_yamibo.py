import pytest
from browser_fixtures import Script

from autosign.plugins import yamibo as site


@pytest.mark.parametrize("text,expected", [
    ("打卡成功", "success"), ("今日已打卡", "already_signed"),
    ("已经签到", "already_signed"), ("需要验证码", "needs_action"),
    ("权限不足", "failed"), ("未知", "uncertain"),
    ("打卡成功".encode().decode("latin1"), "success"),
])
def test_submit(text, expected):
    html = f'<div id="messagetext"><p>{text}</p></div>签到成功'
    ctx = Script(site, [(200, html)], [(200, "打卡")], token="a+b")
    assert ctx.run().status == expected
    assert ctx.events == [site.PAGE, "mark", ("GET", site.PAGE + "&sign=a%2Bb", None)]


def test_wait():
    ctx = Script(site, pages=[(405, "等待")], logged=False)
    assert ctx.run().retryable and ctx.events.count(1) == 9 and not ctx.sent
    ctx = Script(site, pages=[(405, "请完成安全验证")])
    assert ctx.run().status == "needs_action" and ctx.events == [site.PAGE]
    ctx = Script(site, pages=[(200, "今日已打卡")])
    assert ctx.run().status == "already_signed" and not ctx.sent
