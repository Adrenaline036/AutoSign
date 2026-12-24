import re
from urllib.parse import quote

from . import _discuz as discuz

META = dict(id="yamibo", name="百合会", domain="bbs.yamibo.com",
            login_url="https://bbs.yamibo.com/", force_direct=False)
PAGE = "/plugin.php?id=zqlj_sign"
HASH = '#scbar_form > input[name="formhash"]'


async def verify(ctx):
    ctx.readiness_path = PAGE
    result = await discuz.ready(ctx, PAGE, HASH, 10)
    if not isinstance(result, str) and result.status == "failed":
        raise ValueError
    return discuz.verified(result)


async def execute(ctx):
    token = await discuz.ready(ctx, PAGE, HASH, 10)
    if not isinstance(token, str):
        return token
    status, html = await ctx.request(PAGE + "&sign=" + quote(token, safe=""), submit=True)
    block = re.search(r"""id=["']messagetext["'][^>]*>\s*<p[^>]*>(.*?)</p>""", html, re.S | re.I)
    return discuz.verdict(status, block[1] if block else html, "打卡成功|签到成功|成功打卡")
