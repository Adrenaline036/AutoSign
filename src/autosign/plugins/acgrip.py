from __future__ import annotations

import asyncio
import html
import re

from autosign.plugin_sdk import (
    AutoSignPlugin,
    BrowserPostError,
    BrowserTransientReadError,
    PluginCapability,
    PluginContext,
    PluginManifest,
    SignResult,
    SignStatus,
    SubmissionState,
)


class AcgripPlugin(AutoSignPlugin):
    """ACGRip Discuz DSU daily sign-in connector."""

    SIGN_URL = "https://bbs.acgrip.com/dsu_paulsign-sign.html"
    SUBMIT_URL = (
        "https://bbs.acgrip.com/plugin.php"
        "?id=dsu_paulsign:sign&operation=qiandao&infloat=1&inajax=1"
    )
    FORMHASH_SELECTOR = '#qiandao input[name="formhash"]'
    LOGOUT_SELECTOR = 'a[href*="action=logout"]'
    READINESS_ATTEMPTS = 3
    READINESS_TIMEOUT_SECONDS = 20

    manifest = PluginManifest(
        id="acgrip",
        name="ACGRip 动漫字幕论坛",
        version="0.2.0",
        description="使用已保存的登录状态执行 ACGRip 每日签到，并验证返回结果。",
        domains=["bbs.acgrip.com"],
        login_url="https://bbs.acgrip.com/member.php?mod=logging&action=login",
        login_success_selectors=(
            "#um",
            ".vwmy",
            'a[href*="action=logout"]',
        ),
        login_cookie_name_suffixes=("_auth",),
        capabilities={
            PluginCapability.INTERACTIVE_LOGIN,
            PluginCapability.BROWSER_SIGN,
        },
    )

    async def sign(self, context: PluginContext) -> SignResult:
        browser = context.browser
        if browser is None:
            return SignResult(
                status=SignStatus.INTERACTION_REQUIRED,
                message="尚未保存 ACGRip 登录状态，请先完成交互登录。",
                verified=False,
                submission_state=SubmissionState.NOT_STARTED,
            )

        status = await browser.goto(self.SIGN_URL)
        if status is not None and status >= 400:
            return SignResult(
                status=SignStatus.FAILED,
                message=f"ACGRip 签到页面返回 HTTP {status}。",
                verified=False,
                details={"http_status": status},
                submission_state=SubmissionState.NOT_STARTED,
            )

        logout_text: str | None = None
        body: str | None = None
        formhash: str | None = None
        last_body_error: BrowserTransientReadError | None = None
        try:
            async with asyncio.timeout(self.READINESS_TIMEOUT_SECONDS):
                for attempt in range(1, self.READINESS_ATTEMPTS + 1):
                    logout_text = await browser.text_content(self.LOGOUT_SELECTOR)
                    try:
                        body = await browser.body_text()
                        last_body_error = None
                    except BrowserTransientReadError as exc:
                        last_body_error = exc
                        body = None
                    if body is not None and logout_text is not None:
                        formhash = await browser.input_value(self.FORMHASH_SELECTOR)
                        if formhash or self._has_pre_submit_terminal_marker(body):
                            break
                    if attempt < self.READINESS_ATTEMPTS:
                        await asyncio.sleep(0)
        except TimeoutError:
            body = None
        if body is None:
            details: dict[str, object] = {
                "stage": "readiness",
                "error_type": type(last_body_error).__name__
                if last_body_error is not None
                else "ReadinessTimeout",
            }
            if last_body_error is not None and last_body_error.timeout_ms is not None:
                details["timeout_ms"] = last_body_error.timeout_ms
            return SignResult(
                status=SignStatus.FAILED,
                message="在有界等待内未取得可读的 ACGRip 签到页面正文。",
                verified=False,
                details=details,
                submission_state=SubmissionState.NOT_STARTED,
                retryable=True,
            )
        if logout_text is None:
            return SignResult(
                status=SignStatus.INTERACTION_REQUIRED,
                message="ACGRip 登录状态已失效，请重新进行交互登录。",
                verified=False,
                submission_state=SubmissionState.NOT_STARTED,
            )

        if not formhash:
            already_marker = self._find_marker(
                body,
                ("今日已签到", "今天已经签到", "今天已签到", "您今天已经签到过了"),
            )
            if already_marker is not None:
                return SignResult(
                    status=SignStatus.ALREADY_SIGNED,
                    message="ACGRip 今日已经签到。",
                    verified=True,
                    details={"result_excerpt": self._compact_text(body)},
                    submission_state=SubmissionState.NOT_STARTED,
                )
            if "签到时间还未开始" in body or "签到时间已过" in body:
                return SignResult(
                    status=SignStatus.FAILED,
                    message="当前不在 ACGRip 允许的签到时间内。",
                    verified=False,
                    details={"result_excerpt": self._compact_text(body)},
                    submission_state=SubmissionState.NOT_STARTED,
                )
            return SignResult(
                status=SignStatus.FAILED,
                message="ACGRip 签到页面中未找到签到表单，网站结构可能已经变化。",
                verified=False,
                details={"stage": "read_formhash", "result_excerpt": self._compact_text(body)},
                submission_state=SubmissionState.NOT_STARTED,
            )

        try:
            response = await browser.post_form(
                self.SUBMIT_URL,
                {
                    "formhash": formhash,
                    "qdxq": "kx",
                    "qdmode": "3",
                    "todaysay": "",
                    "fastreply": "0",
                },
            )
        except BrowserPostError as exc:
            details = {
                "stage": "post_form",
                "phase": exc.phase,
                "error_type": type(exc).__name__,
                "timings_ms": exc.timings_ms,
            }
            if exc.submission_state is SubmissionState.NOT_STARTED:
                return SignResult(
                    status=SignStatus.FAILED,
                    message="ACGRip 签到提交在请求发出前失败。",
                    verified=False,
                    details=details,
                    submission_state=SubmissionState.NOT_STARTED,
                    retryable=exc.retryable,
                )
            reconciled = await self._reconcile_after_uncertain(browser)
            if reconciled is not None:
                return reconciled.model_copy(
                    update={"details": {**details, **reconciled.details}}
                )
            return SignResult(
                status=SignStatus.UNCERTAIN,
                message="ACGRip 签到请求可能已经发出，结果不确定，未重试。",
                verified=False,
                details=details,
                submission_state=SubmissionState.MAYBE_SENT,
                retryable=False,
            )
        result_text = self._compact_text(response.text)
        details = {
            "http_status": response.status,
            "phase": response.phase,
            "timings_ms": response.timings_ms,
            "result_excerpt": result_text,
        }
        if response.status >= 400:
            return SignResult(
                status=SignStatus.FAILED,
                message=f"ACGRip 签到提交返回 HTTP {response.status}。",
                verified=False,
                details=details,
                submission_state=SubmissionState.RESPONSE_RECEIVED,
            )
        if self._find_marker(
            result_text,
            ("请先登录", "需要先登录", "您需要先登录", "登录后才能"),
        ):
            return SignResult(
                status=SignStatus.INTERACTION_REQUIRED,
                message="ACGRip 登录状态已失效，请重新进行交互登录。",
                verified=False,
                details=details,
                submission_state=SubmissionState.RESPONSE_RECEIVED,
            )
        if self._find_marker(
            result_text,
            (
                "今日已签到",
                "今日已经签到",
                "今天已经签到",
                "今天已签到",
                "已经签到过",
            ),
        ):
            return SignResult(
                status=SignStatus.ALREADY_SIGNED,
                message="ACGRip 今日已经签到。",
                verified=True,
                details=details,
                submission_state=SubmissionState.RESPONSE_RECEIVED,
            )
        if "今日想说内容忘了填" in result_text:
            return SignResult(
                status=SignStatus.FAILED,
                message="ACGRip 拒绝了空签到留言，请检查“今日最想说模式”。",
                verified=False,
                details=details,
                submission_state=SubmissionState.RESPONSE_RECEIVED,
            )
        if self._find_marker(result_text, ("签到成功", "恭喜你签到成功", "签到完毕")):
            return SignResult(
                status=SignStatus.SUCCESS,
                message=result_text[:300] or "ACGRip 签到成功。",
                verified=True,
                details=details,
                submission_state=SubmissionState.RESPONSE_RECEIVED,
            )
        return SignResult(
            status=SignStatus.UNCERTAIN,
            message="ACGRip 已收到完整响应，但无法确认签到结果，结果不确定，未重试。",
            verified=False,
            details=details,
            submission_state=SubmissionState.RESPONSE_RECEIVED,
            retryable=False,
        )

    @classmethod
    def _has_pre_submit_terminal_marker(cls, body: str) -> bool:
        return bool(
            cls._find_marker(
                body,
                (
                    "今日已签到",
                    "今日已经签到",
                    "今天已经签到",
                    "今天已签到",
                    "您今天已经签到过了",
                    "签到时间还未开始",
                    "签到时间已过",
                ),
            )
        )

    async def _reconcile_after_uncertain(self, browser) -> SignResult | None:
        """Perform at most one read-only page check after an uncertain POST."""

        try:
            async with asyncio.timeout(self.READINESS_TIMEOUT_SECONDS):
                await browser.goto(self.SIGN_URL)
                body = await browser.body_text()
        except (BrowserTransientReadError, TimeoutError):
            return None
        except Exception:
            # Reconciliation is a single read-only best-effort check. Any browser
            # failure must preserve the original uncertain, non-retryable outcome.
            return None
        marker = self._find_marker(
            body,
            (
                "今日已签到",
                "今日已经签到",
                "今天已经签到",
                "今天已签到",
                "您今天已经签到过了",
            ),
        )
        if marker is None:
            return None
        return SignResult(
            status=SignStatus.ALREADY_SIGNED,
            message="ACGRip 提交结果曾不确定；只读复核确认今日已经签到。",
            verified=True,
            details={
                "reconciled": True,
                "result_excerpt": self._compact_text(body),
            },
            submission_state=SubmissionState.MAYBE_SENT,
            retryable=False,
        )

    @staticmethod
    def _find_marker(text: str, markers: tuple[str, ...]) -> str | None:
        return next((marker for marker in markers if marker in text), None)

    @staticmethod
    def _compact_text(text: str, *, limit: int = 500) -> str:
        decoded = html.unescape(text)
        decoded = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", decoded, flags=re.DOTALL)
        without_tags = re.sub(r"<[^>]+>", " ", decoded)
        redacted = re.sub(
            r"(?i)\b(formhash|token|authorization|cookie)\s*[=:]\s*[^\s&;]+",
            r"\1=[redacted]",
            without_tags,
        )
        return " ".join(redacted.split())[:limit]
