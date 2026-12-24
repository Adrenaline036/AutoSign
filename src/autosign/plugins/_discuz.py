import re
from html import unescape

from ..executions import Outcome

ACTION = re.compile(r"需要先登录|请先登录|请登录|登录\s*立即注册|您尚未登录|未登录|验证码|安全验证"
                    r"|登录后|请先登入|需要登录")
ALREADY = re.compile("今日已打卡|打过卡|今日已(?:经)?签到|今天已(?:经)?签到|已经签到过了")
LOGOUT = 'a[href*="action=logout"]'


def plain(text):
    try:
        text = text.encode("latin1").decode("utf8")
    except UnicodeError:
        pass
    text = text.replace("<![CDATA[", "").replace("]]>", "")
    return unescape(re.sub("<[^>]+>", " ", text)).strip()


async def ready(ctx, path, selector, attempts):
    status = await ctx.goto(path)
    if status in (401, 403):
        return Outcome("needs_action")
    if status not in (200, 405):
        return Outcome("failed", retryable=status >= 500)
    for index in range(attempts):
        if index:
            await ctx.pause(1)
        body = plain(await ctx.body())
        if ACTION.search(body):
            return Outcome("needs_action")
        if await ctx.has(LOGOUT):
            personal = re.split("签到排行榜|签到排名榜|最新签到|今日签到会员", body)[0]
            if ALREADY.search(personal):
                return Outcome("already_signed")
            token = await ctx.value(selector)
            if token:
                return token
        if await ctx.has('input[name="password"]'):
            return Outcome("needs_action")
    return Outcome("failed", retryable=status == 405)


def verdict(status, raw, success):
    message = plain(raw)
    if status in (401, 403) or ACTION.search(message):
        return Outcome("needs_action")
    if status != 200:
        return Outcome("uncertain")
    if ALREADY.search(message) or "已经签到" in message:
        return Outcome("already_signed")
    if re.search("失败|无权|权限不足|错误", message):
        return Outcome("failed")
    return Outcome("success" if re.search(success, message) else "uncertain")


def verified(value):
    return isinstance(value, str) or value.status == "already_signed"
