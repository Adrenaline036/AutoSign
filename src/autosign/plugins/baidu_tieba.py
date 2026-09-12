from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urlparse

from autosign.plugin_sdk import (
    AutoSignPlugin,
    PluginCapability,
    PluginContext,
    PluginManifest,
    SignResult,
    SignStatus,
    SubmissionState,
)

SleepCallable = Callable[[float], Awaitable[None]]


class _FollowedForumParser(HTMLParser):
    """Extract followed forum names from Baidu's account management table."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.forums: list[str] = []
        self.table_rows = 0
        self._table_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if self._table_depth:
            self._table_depth += 1
        elif "forum_table" in classes:
            self._table_depth = 1
        if not self._table_depth:
            return
        if tag.lower() == "tr":
            self.table_rows += 1
        if tag.lower() != "a":
            return
        href = attributes.get("href")
        if not href:
            return
        parsed = urlparse(href)
        if parsed.path.rstrip("/") != "/f":
            return
        keyword = parse_qs(
            parsed.query,
            encoding="gb18030",
            errors="replace",
        ).get("kw", [""])[0].strip()
        if "\ufffd" in keyword:
            return
        if keyword and keyword not in self.forums:
            self.forums.append(keyword)

    def handle_endtag(self, tag: str) -> None:
        if self._table_depth:
            self._table_depth -= 1


class BaiduTiebaPlugin(AutoSignPlugin):
    """Baidu Tieba followed-forum batch sign-in connector."""

    LOGIN_URL = (
        "https://passport.baidu.com/v2/?login&tpl=tb&u="
        "https%3A%2F%2Ftieba.baidu.com%2Ff%2Flike%2Fmylike"
    )
    TBS_URL = "https://tieba.baidu.com/dc/common/tbs"
    FOLLOWED_URL = "https://tieba.baidu.com/f/like/mylike?pn={page}"
    SIGN_URL = "https://tieba.baidu.com/sign/add"
    MAX_PAGES = 100
    MAX_FORUMS = 500
    SIGN_INTERVAL_SECONDS = 3.0
    CAPTCHA_REQUIRED_CODES = frozenset({"2150040"})
    CAPTCHA_MARKERS = ("need vcode", "需要验证码", "请输入验证码")
    LOGIN_REQUIRED_MARKERS = ("登录", "bduss", "用户未登录")
    RATE_LIMIT_MARKERS = (
        "操作过于频繁",
        "请求过于频繁",
        "too many requests",
        "rate limit",
    )
    HALT_REASONS = frozenset({"captcha_required", "login_required", "rate_limited"})

    manifest = PluginManifest(
        id="baidu_tieba",
        name="百度贴吧",
        version="0.1.2",
        description="获取当前百度账户关注的贴吧并逐吧签到，汇总每个贴吧的结果。",
        domains=["tieba.baidu.com", "passport.baidu.com"],
        login_url=LOGIN_URL,
        login_success_selectors=(
            'a[href*="passport.baidu.com/?logout"]',
            'a[href*="un="]',
            ".u_username",
        ),
        login_cookie_name_suffixes=("BDUSS", "STOKEN"),
        capabilities={
            PluginCapability.INTERACTIVE_LOGIN,
            PluginCapability.BROWSER_SIGN,
        },
    )

    def __init__(self, *, sleep: SleepCallable = asyncio.sleep) -> None:
        self._sleep = sleep

    async def sign(self, context: PluginContext) -> SignResult:
        browser = context.browser
        if browser is None:
            return SignResult(
                status=SignStatus.INTERACTION_REQUIRED,
                message="尚未保存百度贴吧登录状态，请先完成交互登录。",
                verified=False,
            )

        status = await browser.goto(self.TBS_URL)
        if status is not None and status >= 400:
            return SignResult(
                status=SignStatus.FAILED,
                message=f"百度贴吧登录态接口返回 HTTP {status}。",
                verified=False,
                details={"stage": "read_tbs", "http_status": status},
            )
        session_data = self._parse_json(await browser.body_text())
        if session_data is None:
            return SignResult(
                status=SignStatus.FAILED,
                message="百度贴吧登录态接口返回了无法识别的内容。",
                verified=False,
                details={"stage": "read_tbs"},
            )
        if not self._is_true(session_data.get("is_login")):
            return SignResult(
                status=SignStatus.INTERACTION_REQUIRED,
                message="百度贴吧登录状态已失效，请重新进行交互登录。",
                verified=False,
            )
        tbs = str(session_data.get("tbs", "")).strip()
        if not tbs:
            return SignResult(
                status=SignStatus.FAILED,
                message="百度贴吧没有返回签到所需的 tbs，暂未提交任何签到。",
                verified=False,
                details={"stage": "read_tbs"},
            )

        forums, list_error = await self._load_followed_forums(browser)
        if list_error is not None:
            return list_error
        if not forums:
            return SignResult(
                status=SignStatus.ALREADY_SIGNED,
                message="当前百度账户没有关注的贴吧，无需签到。",
                verified=True,
                details={
                    "total": 0,
                    "attempted": 0,
                    "success": 0,
                    "already_signed": 0,
                    "failed": 0,
                    "interaction_required": 0,
                    "not_attempted": 0,
                    "not_attempted_forums": [],
                    "forums": [],
                },
            )

        results: list[dict[str, Any]] = []
        halt_reason: str | None = None
        halted_at_forum: str | None = None
        for index, forum in enumerate(forums):
            if index:
                await self._sleep(self.SIGN_INTERVAL_SECONDS)
            response = await browser.post_form(
                self.SIGN_URL,
                {"ie": "utf-8", "kw": forum, "tbs": tbs},
            )
            item = self._classify_sign_response(forum, response.status, response.text)
            item["sequence"] = index + 1
            if response.timings_ms:
                item["timings_ms"] = dict(response.timings_ms)
            results.append(item)
            reason = str(item.get("reason", ""))
            if reason in self.HALT_REASONS:
                halt_reason = reason
                halted_at_forum = forum
                break

        success_count = sum(item["status"] == "success" for item in results)
        already_count = sum(item["status"] == "already_signed" for item in results)
        failed_items = [item for item in results if item["status"] == "failed"]
        login_items = [item for item in results if item["status"] == "interaction_required"]
        not_attempted_forums = forums[len(results) :]
        details = {
            "total": len(forums),
            "attempted": len(results),
            "success": success_count,
            "already_signed": already_count,
            "failed": len(failed_items),
            "interaction_required": len(login_items),
            "not_attempted": len(not_attempted_forums),
            "not_attempted_forums": not_attempted_forums,
            "sign_interval_seconds": self.SIGN_INTERVAL_SECONDS,
            "forums": results,
        }
        if halt_reason is not None:
            details["halt_reason"] = halt_reason
            details["halted_at_forum"] = halted_at_forum
        summary = (
            f"百度贴吧共发现 {len(forums)} 个关注吧，已尝试 {len(results)} 个："
            f"签到成功 {success_count} 个，今日已签 {already_count} 个，"
            f"失败 {len(failed_items)} 个，需要人工处理 {len(login_items)} 个。"
        )
        if login_items:
            if halt_reason == "captcha_required":
                action = "贴吧要求验证码"
            else:
                action = "签到期间登录状态失效"
            return SignResult(
                status=SignStatus.INTERACTION_REQUIRED,
                message=(
                    f"{summary} {action}，已停止后续 {len(not_attempted_forums)} 个请求；"
                    "请在贴吧官方页面完成人工处理，AutoSign 不会自动重试。"
                ),
                verified=False,
                details=details,
                submission_state=SubmissionState.RESPONSE_RECEIVED,
                retryable=False,
            )
        if failed_items:
            if halt_reason == "rate_limited":
                return SignResult(
                    status=SignStatus.FAILED,
                    message=(
                        f"{summary} 检测到贴吧频率限制，已停止后续 "
                        f"{len(not_attempted_forums)} 个请求，AutoSign 不会自动重试。"
                    ),
                    verified=False,
                    details=details,
                    submission_state=SubmissionState.RESPONSE_RECEIVED,
                    retryable=False,
                )
            failed_names = "、".join(item["forum"] for item in failed_items[:5])
            if len(failed_items) > 5:
                failed_names += "等"
            return SignResult(
                status=SignStatus.FAILED,
                message=f"{summary} 失败贴吧：{failed_names}",
                verified=False,
                details=details,
                submission_state=SubmissionState.RESPONSE_RECEIVED,
                retryable=False,
            )
        if success_count:
            return SignResult(
                status=SignStatus.SUCCESS,
                message=summary,
                verified=True,
                details=details,
                submission_state=SubmissionState.RESPONSE_RECEIVED,
            )
        return SignResult(
            status=SignStatus.ALREADY_SIGNED,
            message=summary,
            verified=True,
            details=details,
            submission_state=SubmissionState.RESPONSE_RECEIVED,
        )

    async def _load_followed_forums(self, browser: Any) -> tuple[list[str], SignResult | None]:
        forums: list[str] = []
        recognized_page = False
        unparsed_data_rows = 0
        for page_number in range(1, self.MAX_PAGES + 1):
            status = await browser.goto(self.FOLLOWED_URL.format(page=page_number))
            if status is not None and status >= 400:
                return [], SignResult(
                    status=SignStatus.FAILED,
                    message=f"百度贴吧关注列表返回 HTTP {status}。",
                    verified=False,
                    details={
                        "stage": "list_followed_forums",
                        "page": page_number,
                        "http_status": status,
                    },
                )
            page_html = await browser.html_content()
            recognized_page = recognized_page or (
                "forum_table" in page_html or "管理我喜欢的吧" in page_html
            )
            parser = _FollowedForumParser()
            parser.feed(page_html)
            unparsed_data_rows += max(0, parser.table_rows - 1 - len(parser.forums))
            new_forums = [name for name in parser.forums if name not in forums]
            if not new_forums:
                break
            forums.extend(new_forums)
            if len(forums) >= self.MAX_FORUMS:
                forums = forums[: self.MAX_FORUMS]
                break

        if not recognized_page or unparsed_data_rows:
            return [], SignResult(
                status=SignStatus.FAILED,
                message="未能识别百度贴吧关注列表，页面结构可能已经变化。",
                verified=False,
                details={"stage": "parse_followed_forums"},
            )
        return forums, None

    @classmethod
    def _classify_sign_response(
        cls,
        forum: str,
        http_status: int,
        response_text: str,
    ) -> dict[str, Any]:
        payload = cls._parse_json(response_text)
        error_text = str(payload.get("error", "") if payload else "").strip()
        result_code = payload.get("no") if payload else None
        excerpt = " ".join((error_text or response_text).split())[:200]
        marker_text = " ".join(response_text.split()).casefold()
        code_text = str(result_code).strip()
        if code_text in cls.CAPTCHA_REQUIRED_CODES or any(
            marker.casefold() in marker_text for marker in cls.CAPTCHA_MARKERS
        ):
            status = "interaction_required"
            reason = "captcha_required"
        elif any(marker.casefold() in marker_text for marker in cls.LOGIN_REQUIRED_MARKERS):
            status = "interaction_required"
            reason = "login_required"
        elif http_status == 429 or any(
            marker.casefold() in marker_text for marker in cls.RATE_LIMIT_MARKERS
        ):
            status = "failed"
            reason = "rate_limited"
        elif http_status < 400 and code_text == "0":
            status = "success"
            reason = "signed"
        elif code_text == "1101" or any(
            marker in error_text for marker in ("已经签", "已签到", "签过")
        ):
            status = "already_signed"
            reason = "already_signed"
        else:
            status = "failed"
            reason = "server_rejected"
        return {
            "forum": forum,
            "status": status,
            "reason": reason,
            "code": result_code,
            "http_status": http_status,
            "message": excerpt,
        }

    @staticmethod
    def _parse_json(text: str) -> dict[str, Any] | None:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end < start:
            return None
        try:
            payload = json.loads(text[start : end + 1])
        except (TypeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    @staticmethod
    def _is_true(value: Any) -> bool:
        return value is True or str(value).strip() == "1"
