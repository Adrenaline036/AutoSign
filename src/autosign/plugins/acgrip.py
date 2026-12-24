from ..executions import Outcome
from . import _discuz as discuz

META = dict(id="acgrip", name="ACGRip", domain="bbs.acgrip.com",
            login_url="https://bbs.acgrip.com/member.php?mod=logging&action=login",
            login_query="mod=logging&action=login", force_direct=False)
PAGE = "/dsu_paulsign-sign.html"
HASH = '#qiandao input[name="formhash"]'
SIGN = "/plugin.php?id=dsu_paulsign:sign&operation=qiandao&infloat=1&inajax=1"


async def verify(ctx):
    return discuz.verified(await discuz.ready(ctx, PAGE, HASH, 8))


async def execute(ctx):
    token = await discuz.ready(ctx, PAGE, HASH, 8)
    if not isinstance(token, str):
        return token
    try:
        status, text = await ctx.request(SIGN, submit=True, form={
            "formhash": token, "qdxq": "kx", "qdmode": "3",
        })
        result = discuz.verdict(status, text, "签到成功|签到完毕")
        if result.status != "uncertain":
            return result
    except Exception:
        if not ctx.sent:
            raise
    try:
        check = await discuz.ready(ctx, PAGE, HASH, 1)
        if isinstance(check, Outcome) and check.status in ("already_signed", "needs_action"):
            return check
    except Exception:
        pass
    return Outcome("uncertain")
