import re
import time
from dataclasses import replace
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from ..contracts import Problem
from ..executions import Outcome

FIRST = "/f/like/mylike?pn=1"


def has_session(cookies):
    for item in cookies:
        expiry = item.get("expires", -1)
        if (item.get("name") == "STOKEN"
                and item.get("domain", "").lower() in ("tieba.baidu.com", ".tieba.baidu.com")
                and item.get("path") == "/" and item.get("value", "").strip()
                and type(expiry) in (int, float) and (expiry == -1 or expiry > time.time())):
            return True
    return False


def check_snapshot(storage):
    if not has_session(storage["cookies"]):
        raise Problem("LOGIN_INCOMPLETE", 409)


META = dict(return_path=FIRST, check_snapshot=check_snapshot,
            id="baidu_tieba", name="百度贴吧", domain="tieba.baidu.com",
            login_hosts=("passport.baidu.com",), login_url="https://passport.baidu.com/v2/?login&tpl=tb",
            login_query="login&tpl=tb", force_direct=False, timeout=3600)
PAGES, LIMIT = 100, 500
ACTION = re.compile(r"验证码|安全验证|need vcode|未登录|请登录|重新登录|bduss|登录失效", re.I)
RATE = re.compile(r"频繁|频率|too many requests|rate limit", re.I)


def keyword(query, label):
    if re.search(r"%(?![\da-fA-F]{2})", query):
        raise ValueError
    choices = set()
    for codec in ("utf-8", "gb18030"):
        try:
            values = parse_qs(query, encoding=codec, errors="strict", keep_blank_values=True)
        except UnicodeError:
            continue
        name, = values.get("kw", ())
        if not name.strip() or any(ord(c) < 32 or c == "�" for c in name):
            raise ValueError
        choices.add(name)
    if len(choices) == 1:
        return choices.pop()
    matches = [n for n in choices if label in (n, n+"吧")]
    name, = matches
    return name


class Forums(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.names = {}
        self.page = page
        self.container = self.anchor = None
        self.depth = 0
        self.more = self.hint = False
        self.row = None

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if not self.container and "forum_table" in (fields.get("class") or "").split():
            self.container = tag
        if tag == self.container:
            self.depth += 1
        if self.depth and tag == "tr":
            self.end_row()
            self.row = []
        if tag == "th" and not any(t.strip() for t in self.row or []):
            self.row = None
        if tag == "a":
            if self.anchor is not None:
                raise ValueError
            self.anchor = fields.get("href") or ""
            self.text = []

    def handle_data(self, text):
        if self.anchor is not None:
            self.text.append(text)
        elif text.strip() == "下一页":
            self.hint = True
        if self.row is not None:
            self.row.append(text)

    def end_row(self):
        if self.row is not None:
            text = "".join(self.row).strip()
            if text and not re.search("贴吧名称|贴吧名|吧名|下一页|上一页|共[0-9]+条", text):
                raise ValueError
        self.row = None

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            href, self.anchor = self.anchor, None
            self.link(href, "".join(self.text).strip())
        if tag == "tr":
            self.end_row()
        if tag == self.container:
            self.depth -= 1
            if not self.depth:
                self.end_row()
                self.container = None

    def link(self, href, label):
        url = urlsplit(href)
        local = url.scheme in ("", "http", "https") and url.netloc in ("", META["domain"])
        path = url.path.rstrip("/")
        if self.depth and path == "/f":
            if not local or href.startswith("///") or "\\" in href:
                raise ValueError
            self.names[keyword(url.query, label)] = None
            self.row = None
            return
        next_label = "下一页" in label
        if path in ("", "mylike", "/f/like/mylike") and "pn=" in url.query:
            if not path and url.netloc:
                self.hint = True
                return
            values = parse_qs(url.query, keep_blank_values=True).get("pn", [])
            if local and values == [str(self.page+1)]:
                self.more = True
                return
            if any(v.isdecimal() and int(v) > self.page for v in values):
                self.hint = True
        if next_label:
            self.hint = True


async def identity(ctx):
    status, data, text = await ctx.payload("/dc/common/tbs")
    if status in (401, 403) or ACTION.search(text) or str(data.get("is_login")) == "0":
        return Outcome("needs_action")
    if status != 200:
        return Outcome("failed", retryable=status >= 500)
    token = data.get("tbs")
    if (str(data.get("is_login")) not in ("1", "True")
            or not isinstance(token, str) or not token.strip()):
        return Outcome("failed")
    return token


async def verify(ctx):
    if not await session_ready(ctx):
        raise Problem("LOGIN_INCOMPLETE", 409)
    token = await identity(ctx)
    if isinstance(token, Outcome):
        if token.status == "needs_action":
            raise Problem("LOGIN_INCOMPLETE", 409)
        raise Problem("LOGIN_CHECK_FAILED", 503)
    result = await followed(ctx, first_only=True)
    if isinstance(result, Outcome):
        if result.status == "needs_action":
            raise Problem("LOGIN_INCOMPLETE", 409)
        raise Problem("LOGIN_CHECK_FAILED", 503)
    return True


async def session_ready(ctx):
    return has_session(await ctx.page.context.cookies(ctx.url(FIRST)))


async def followed(ctx, *, first_only=False):
    names = {}
    for page in range(1, PAGES + 1):
        try:
            status, html = await ctx.request(f"/f/like/mylike?pn={page}")
        except Exception:
            return Outcome("failed", retryable=True, reason="fetch")
        if status in (401, 403) or ACTION.search(html):
            return Outcome("needs_action", reason="challenge")
        if status != 200:
            return Outcome("failed", retryable=status >= 500, reason="fetch")
        parser = Forums(page)
        try:
            parser.feed(html)
            parser.close()
        except (ValueError, AssertionError):
            return Outcome("failed", reason="parse")
        if parser.depth or parser.anchor is not None or not parser.names:
            return Outcome("failed", reason="parse")
        if not parser.names.keys() - names.keys() or (parser.hint and not parser.more):
            return Outcome("failed", reason="paging")
        names.update(parser.names)
        if len(names) > LIMIT:
            return Outcome("failed", reason="limit")
        if first_only or not parser.more:
            return list(names)
    return Outcome("failed", reason="limit")


def classify(status, data, text):
    code = str(data.get("no"))
    if status in (401, 403) or code == "2150040" or ACTION.search(text):
        return "needs_action"
    if status == 429 or RATE.search(text):
        return "failed"
    if status != 200:
        return "uncertain"
    error = str(data.get("error", ""))
    if re.search("失败|错误|未签到|尚未签|不能签|禁止|拒绝|未签过|未曾签|未成功", text):
        return "failed"
    if code == "1101" or re.search("已经签|已签到|签过", error):
        return "already_signed"
    if code == "0":
        return "success"
    return "failed" if code.isdigit() and error else "uncertain"


async def execute(ctx):
    stages = []
    start = time.monotonic()

    def elapsed(key):
        nonlocal start
        now = time.monotonic()
        stages.append((key, int((now-start)*1000)))
        start = now
        return tuple(stages)

    try:
        token = await identity(ctx)
    except Exception:
        token = Outcome("failed", retryable=True)
    elapsed("verify")
    if isinstance(token, Outcome):
        reason = "challenge" if token.status == "needs_action" else "identity"
        return replace(token, reason=reason, stages=tuple(stages))
    if not await session_ready(ctx):
        return Outcome("needs_action", reason="incomplete", stages=tuple(stages))
    names = await followed(ctx)
    elapsed("follows")
    if isinstance(names, Outcome):
        return replace(names, stages=tuple(stages))
    items = [(name, "skipped") for name in names]
    reason = ""
    final = "already_signed"
    for index, name in enumerate(names):
        ctx.progress = tuple(items)
        if index:
            await ctx.pause(3)
        items[index] = (name, "uncertain")
        ctx.progress = tuple(items)
        form = {"ie": "utf-8", "kw": name, "tbs": token}
        try:
            response = await ctx.payload("/sign/add", submit=True, form=form)
            code = classify(*response)
            if code == "failed":
                reason = "rate" if response[0] == 429 or RATE.search(response[2]) else "rejected"
        except Exception:
            if not ctx.sent:
                raise
            code = "uncertain"
        items[index] = (name, code)
        if code == "success":
            final = code
        elif code != "already_signed":
            final = code
            break
    reason = {"needs_action": "challenge", "uncertain": "unknown"}.get(final, reason)
    return Outcome(final, forums=tuple(items), reason=reason, stages=elapsed("submit"))
