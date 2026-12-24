import re

from ..executions import Outcome

META = dict(id="ablesci", name="科研通", domain="www.ablesci.com",
            login_url="https://www.ablesci.com/site/login", force_direct=True)
ACTION = re.compile(r"验证码|安全验证|人机验证|请.*?登录|重新登录|尚未登录|登录失效|未登录|"
                    r"captcha|sign in required|/site/login", re.I)
DUPLICATE = re.compile(
    r"(今天|今日)(已(?:经)?|早已)(?:于[\d:\-年月日时分秒 ]{1,30})?签到(?:过|成功)?"
)
IDENTITY = ".mobile-hide.able-head-user-vip-username, a[href*='/site/logout']"


async def check(ctx):
    status = await ctx.goto("/")
    if status in (401, 403):
        return Outcome("needs_action")
    if status != 200:
        return Outcome("failed", retryable=status >= 500)
    text = await ctx.body()
    if re.search(r"验证码|安全验证|人机验证|captcha|重新登录|尚未登录|登录失效|未登录|请先登录"
                 r"|^请登录$|sign in required", text.strip(), re.I):
        return Outcome("needs_action")
    if not await ctx.has(IDENTITY):
        return Outcome("needs_action")
    return None


async def verify(ctx):
    return await check(ctx) is None


def classify(status, data, text):
    if (status in (401, 403) or ACTION.search(text)
            or ACTION.search(str(data))):
        return "needs_action"
    if status != 200 or not data:
        return "uncertain"
    msg = data.get("msg", data.get("message"))
    if not isinstance(msg, str) or data.get("message", msg) != msg:
        return "uncertain"
    if re.search("未签到|尚未签|没有签到|昨天|明天再|异常|错误", msg):
        return "uncertain"
    if re.search("未能签到|无法签到|没有成功|无法确认|未完成|不能签到|未签到成功|签到不成功", msg):
        return "uncertain"
    if DUPLICATE.search(msg):
        return "already_signed"
    code = data.get("code")
    if (type(code) in (int, str) and str(code) == "0"
            and re.search(r"^(?:恭喜[您你]?[，,！! ]*)?[您你]?(?:今天|今日)?签到成功",
                          msg.strip())
            and not re.search("失败|未成功|未能|不成功|如果|可签到", msg)):
        return "success"
    return "uncertain"


async def execute(ctx):
    problem = await check(ctx)
    if problem:
        return problem
    return Outcome(classify(*await ctx.payload("/user/sign", submit=True)))
