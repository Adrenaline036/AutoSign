from __future__ import annotations

import json

import pytest

import autosign.plugin_sdk as plugin_sdk
from autosign.plugin_sdk import (
    BrowserPostError,
    BrowserResponse,
    BrowserTransientReadError,
    PluginContext,
    SignStatus,
    SubmissionState,
)
from autosign.plugins.acgrip import AcgripPlugin


class FakeAcgripBrowser:
    def __init__(
        self,
        *,
        logged_in: bool = True,
        formhash: str | None = "form-token",
        body: str = "今天签到了吗？",
        response_text: str = "签到成功，获得 2 枚VC币",
        response_status: int = 200,
        page_status: int = 200,
        body_values: list[str | Exception] | None = None,
        response_url: str | None = None,
        post_error: BrowserPostError | None = None,
    ) -> None:
        self.logged_in = logged_in
        self.formhash = formhash
        self.body = body
        self.response_text = response_text
        self.response_status = response_status
        self.page_status = page_status
        self.body_values = list(body_values or [])
        self.response_url = response_url
        self.post_error = post_error
        self.visits: list[str] = []
        self.submissions: list[tuple[str, dict[str, str]]] = []
        self.body_text_calls = 0

    async def goto(self, url: str, *, referrer: str | None = None) -> int:
        self.visits.append(url)
        return self.page_status

    async def input_value(self, _selector: str) -> str | None:
        return self.formhash

    async def text_content(self, selector: str) -> str | None:
        if "logout" in selector and self.logged_in:
            return "退出"
        return None

    async def body_text(self) -> str:
        self.body_text_calls += 1
        if self.body_values:
            value = self.body_values.pop(0)
            if isinstance(value, Exception):
                raise value
            return value
        return self.body

    async def post_form(
        self,
        url: str,
        data: dict[str, str],
    ) -> BrowserResponse:
        self.submissions.append((url, data))
        if self.post_error is not None:
            raise self.post_error
        return BrowserResponse(
            status=self.response_status,
            url=self.response_url or url,
            text=self.response_text,
        )


@pytest.mark.asyncio
async def test_acgrip_sign_success() -> None:
    browser = FakeAcgripBrowser(response_text="<root><![CDATA[签到成功，获得 2 枚VC币]]></root>")

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.SUCCESS
    assert result.verified is True
    assert browser.visits == [AcgripPlugin.SIGN_URL]
    assert browser.submissions == [
        (
            AcgripPlugin.SUBMIT_URL,
            {
                "formhash": "form-token",
                "qdxq": "kx",
                "qdmode": "3",
                "todaysay": "",
                "fastreply": "0",
            },
        )
    ]


@pytest.mark.asyncio
async def test_acgrip_already_signed_does_not_submit() -> None:
    browser = FakeAcgripBrowser(
        formhash=None,
        body="您今天已经签到过了，签到排名 25",
    )

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.ALREADY_SIGNED
    assert result.verified is True
    assert browser.submissions == []


@pytest.mark.asyncio
async def test_acgrip_recognizes_exact_post_already_signed_response() -> None:
    browser = FakeAcgripBrowser(
        response_text="<root><![CDATA[您今日已经签到，请明天再来！]]></root>",
    )

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.ALREADY_SIGNED
    assert result.verified is True
    assert len(browser.submissions) == 1


@pytest.mark.asyncio
async def test_acgrip_recovers_from_transient_body_timeout_before_submit() -> None:
    browser = FakeAcgripBrowser(
        formhash=None,
        body_values=[
            BrowserTransientReadError("body was not readable before submit"),
            "您今天已经签到过了，签到排名 25",
        ],
    )

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.ALREADY_SIGNED
    assert result.verified is True
    assert result.retryable is False
    assert browser.body_text_calls == 2
    assert browser.submissions == []


@pytest.mark.asyncio
async def test_acgrip_persistent_pre_submit_body_timeout_is_retryable() -> None:
    submission_state = getattr(plugin_sdk, "SubmissionState", None)
    assert submission_state is not None, "SubmissionState is required"
    browser = FakeAcgripBrowser(
        body_values=[
            BrowserTransientReadError("body unavailable")
            for _ in range(3)
        ],
    )

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.FAILED
    assert result.verified is False
    assert result.submission_state is submission_state.NOT_STARTED
    assert result.retryable is True
    assert result.details["stage"] == "readiness"
    assert browser.submissions == []


@pytest.mark.asyncio
async def test_acgrip_ignores_other_users_already_signed_in_leaderboard() -> None:
    browser = FakeAcgripBrowser(
        body=(
            "今天签到了吗？请选择您此刻的心情图片 "
            "签到排行榜 用户甲 今天已签到 用户乙 今天已签到"
        ),
        response_text="签到成功，获得 2 枚VC币",
    )

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.SUCCESS
    assert result.verified is True
    assert len(browser.submissions) == 1


@pytest.mark.asyncio
async def test_acgrip_expired_session_requires_login() -> None:
    browser = FakeAcgripBrowser(logged_in=False, body="登录 立即注册")

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.INTERACTION_REQUIRED
    assert result.verified is False
    assert browser.submissions == []


@pytest.mark.asyncio
async def test_acgrip_missing_form_is_failure() -> None:
    browser = FakeAcgripBrowser(formhash=None, body="今天签到了吗？")

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.FAILED
    assert result.details["stage"] == "read_formhash"


@pytest.mark.asyncio
async def test_acgrip_submit_login_prompt_requires_login() -> None:
    browser = FakeAcgripBrowser(response_text="您需要先登录才能继续本操作")

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.INTERACTION_REQUIRED
    assert result.verified is False


@pytest.mark.asyncio
async def test_acgrip_unknown_complete_response_is_uncertain_and_not_retryable() -> None:
    browser = FakeAcgripBrowser(response_text="<root>未知响应</root>")

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    uncertain_status = getattr(SignStatus, "UNCERTAIN", None)
    submission_state = getattr(plugin_sdk, "SubmissionState", None)
    assert uncertain_status is not None, "SignStatus.UNCERTAIN is required"
    assert submission_state is not None, "SubmissionState is required"
    assert result.status is uncertain_status
    assert result.verified is False
    assert result.submission_state is submission_state.RESPONSE_RECEIVED
    assert result.retryable is False
    assert result.details["result_excerpt"] == "未知响应"


@pytest.mark.asyncio
async def test_acgrip_retries_only_typed_not_started_post_failure() -> None:
    browser = FakeAcgripBrowser(
        post_error=BrowserPostError(
            "fetch was not called",
            phase="not_started",
            submission_state=SubmissionState.NOT_STARTED,
            retryable=True,
        )
    )

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.FAILED
    assert result.submission_state is SubmissionState.NOT_STARTED
    assert result.retryable is True
    assert len(browser.submissions) == 1
    assert browser.visits == [AcgripPlugin.SIGN_URL]


@pytest.mark.asyncio
async def test_acgrip_keeps_maybe_sent_unknown_without_resubmitting() -> None:
    browser = FakeAcgripBrowser(
        body_values=["今天签到了吗？", "仍然无法确认今日签到"],
        post_error=BrowserPostError(
            "response body did not complete",
            phase="headers_received",
            submission_state=SubmissionState.MAYBE_SENT,
            retryable=False,
        ),
    )

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.UNCERTAIN
    assert result.submission_state is SubmissionState.MAYBE_SENT
    assert result.retryable is False
    assert len(browser.submissions) == 1
    assert browser.visits == [AcgripPlugin.SIGN_URL, AcgripPlugin.SIGN_URL]


@pytest.mark.asyncio
async def test_acgrip_read_only_reconciliation_can_verify_already_signed() -> None:
    browser = FakeAcgripBrowser(
        body_values=["今天签到了吗？", "您今天已经签到过了，签到排名 25"],
        post_error=BrowserPostError(
            "response body did not complete",
            phase="aborted",
            submission_state=SubmissionState.MAYBE_SENT,
            retryable=False,
        ),
    )

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.ALREADY_SIGNED
    assert result.submission_state is SubmissionState.MAYBE_SENT
    assert result.verified is True
    assert result.retryable is False
    assert result.details["reconciled"] is True
    assert len(browser.submissions) == 1


@pytest.mark.asyncio
async def test_acgrip_diagnostics_do_not_persist_response_query_values() -> None:
    browser = FakeAcgripBrowser(
        response_text="签到成功，获得 2 枚VC币",
        response_url=(
            "https://bbs.acgrip.com/plugin.php?formhash=test-only-secret&token=not-stored"
        ),
    )

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )
    serialized_details = json.dumps(result.details, ensure_ascii=False)

    assert "test-only-secret" not in serialized_details
    assert "not-stored" not in serialized_details
    assert "formhash=" not in serialized_details


@pytest.mark.asyncio
async def test_acgrip_missing_daily_message_is_reported_clearly() -> None:
    browser = FakeAcgripBrowser(
        response_text="您的今日想说内容忘了填，请修改后再次提交!",
    )

    result = await AcgripPlugin().sign(
        PluginContext(account_id="a1", account_label="ACGRip", browser=browser)
    )

    assert result.status is SignStatus.FAILED
    assert result.verified is False
    assert result.message == "ACGRip 拒绝了空签到留言，请检查“今日最想说模式”。"
