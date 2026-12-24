import pytest
from browser_fixtures import Script

from autosign.plugins import acgrip as site


@pytest.mark.parametrize("msg,expected", [
    ("签到成功", "success"), ("请先登录", "needs_action"), ("签到失败", "failed"),
    ("您今天已经签到过了", "already_signed"),
])
def test_dsu(msg, expected):
    ctx = Script(site, [(200, msg)], [(200, "签到")])
    assert ctx.run().status == expected
    assert ctx.events == [site.PAGE, "mark", ("POST", site.SIGN, {
        "formhash": "TEST_HASH", "qdxq": "kx", "qdmode": "3"})]


@pytest.mark.parametrize("msg,expected", [
    ("今天已签到", "already_signed"), ("安全验证", "needs_action"), ("签到", "uncertain")
])
def test_read_once(msg, expected):
    ctx = Script(site, [TimeoutError()], [(200, "签到"), (200, msg)])
    result = ctx.run()
    assert result.status == expected and not result.retryable
    assert len(ctx.events) == 4 and ctx.events[-1] == site.PAGE


def test_not_ready():
    ctx = Script(site, pages=[(200, "等待")], token="")
    assert ctx.run().status == "failed" and ctx.events.count(1) == 7 and not ctx.sent

def test_personal_only():
    ctx = Script(site, [(200, "<root><![CDATA[签到成功]]></root>")],
                 [(200, "今天签到了吗？签到排行榜 用户甲 今天已签到")])
    assert ctx.run().status == "success" and ctx.sent
    ctx = Script(site, [(200, "您需要先登录才能继续本操作")], [(200, "签到")])
    assert ctx.run().status == "needs_action"
