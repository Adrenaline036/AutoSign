from __future__ import annotations

import pytest
from pydantic import ValidationError

import autosign.plugin_sdk as plugin_sdk
from autosign.plugin_sdk import (
    AutoSignPlugin,
    PluginContext,
    PluginManifest,
    SessionState,
    SignResult,
    SignStatus,
)


def _submission_contract():
    submission_state = getattr(plugin_sdk, "SubmissionState", None)
    retry_predicate = getattr(plugin_sdk, "sign_result_may_retry", None)
    assert submission_state is not None, "SubmissionState is required by the 0.18.1 contract"
    assert callable(retry_predicate), "sign_result_may_retry() must be the only retry predicate"
    return submission_state, retry_predicate


class MinimalPlugin(AutoSignPlugin):
    manifest = PluginManifest(id="minimal", name="Minimal", version="1.0.0")

    async def sign(self, context: PluginContext) -> SignResult:
        return SignResult(status=SignStatus.SUCCESS, message="ok", verified=True)


@pytest.mark.parametrize(
    ("status", "verified"),
    [
        (SignStatus.SUCCESS, True),
        (SignStatus.ALREADY_SIGNED, True),
        (SignStatus.FAILED, False),
        (SignStatus.INTERACTION_REQUIRED, False),
    ],
)
def test_sign_result_accepts_consistent_verification(
    status: SignStatus,
    verified: bool,
) -> None:
    result = SignResult(status=status, message="contract test", verified=verified)

    assert result.status is status
    assert result.verified is verified


@pytest.mark.parametrize(
    ("status", "verified"),
    [
        (SignStatus.SUCCESS, False),
        (SignStatus.ALREADY_SIGNED, False),
        (SignStatus.FAILED, True),
        (SignStatus.INTERACTION_REQUIRED, True),
    ],
)
def test_sign_result_rejects_inconsistent_verification(
    status: SignStatus,
    verified: bool,
) -> None:
    with pytest.raises(ValidationError, match="verified must be true only"):
        SignResult(status=status, message="contract test", verified=verified)


def test_sign_result_model_copy_accepts_consistent_metadata_update() -> None:
    result = SignResult(
        status=SignStatus.SUCCESS,
        message="contract test",
        verified=True,
    )

    copied = result.model_copy(update={"plugin_id": "demo", "account_id": "account-1"})

    assert copied.plugin_id == "demo"
    assert copied.account_id == "account-1"
    assert copied.status is SignStatus.SUCCESS
    assert copied.verified is True


@pytest.mark.parametrize(
    ("result", "update"),
    [
        (
            SignResult(
                status=SignStatus.SUCCESS,
                message="contract test",
                verified=True,
            ),
            {"verified": False},
        ),
        (
            SignResult(
                status=SignStatus.FAILED,
                message="contract test",
                verified=False,
            ),
            {"status": SignStatus.SUCCESS},
        ),
    ],
)
def test_sign_result_model_copy_rejects_inconsistent_update(
    result: SignResult,
    update: dict[str, object],
) -> None:
    with pytest.raises(ValidationError, match="verified must be true only"):
        result.model_copy(update=update)


def test_sign_result_v1_default_is_unspecified_and_not_retryable() -> None:
    submission_state, retry_predicate = _submission_contract()

    result = SignResult(
        status=SignStatus.FAILED,
        message="legacy plugin failure",
        verified=False,
    )

    assert result.submission_state is submission_state.UNSPECIFIED
    assert result.retryable is False
    assert retry_predicate(result) is False


def test_sign_result_retry_predicate_only_allows_confirmed_pre_submit_failure() -> None:
    submission_state, retry_predicate = _submission_contract()

    retryable = SignResult(
        status=SignStatus.FAILED,
        message="body was not readable before submit",
        verified=False,
        submission_state=submission_state.NOT_STARTED,
        retryable=True,
    )
    deterministic_failure = SignResult(
        status=SignStatus.FAILED,
        message="server rejected the request",
        verified=False,
        submission_state=submission_state.RESPONSE_RECEIVED,
        retryable=False,
    )

    assert retry_predicate(retryable) is True
    assert retry_predicate(deterministic_failure) is False


def test_sign_result_uncertain_can_represent_transport_or_business_uncertainty() -> None:
    submission_state, retry_predicate = _submission_contract()
    uncertain_status = getattr(SignStatus, "UNCERTAIN", None)
    assert uncertain_status is not None, "SignStatus.UNCERTAIN is required"

    headers_only = SignResult(
        status=uncertain_status,
        message="headers arrived but the response body did not complete",
        verified=False,
        submission_state=submission_state.MAYBE_SENT,
        retryable=False,
    )
    unknown_complete_body = SignResult(
        status=uncertain_status,
        message="the complete response body has no recognized business result",
        verified=False,
        submission_state=submission_state.RESPONSE_RECEIVED,
        retryable=False,
    )

    assert retry_predicate(headers_only) is False
    assert retry_predicate(unknown_complete_body) is False


@pytest.mark.parametrize(
    ("status_name", "state_name", "retryable", "verified", "may_retry"),
    [
        ("SUCCESS", "UNSPECIFIED", False, True, False),
        ("SUCCESS", "RESPONSE_RECEIVED", False, True, False),
        ("ALREADY_SIGNED", "UNSPECIFIED", False, True, False),
        ("ALREADY_SIGNED", "NOT_STARTED", False, True, False),
        ("ALREADY_SIGNED", "MAYBE_SENT", False, True, False),
        ("ALREADY_SIGNED", "RESPONSE_RECEIVED", False, True, False),
        ("FAILED", "UNSPECIFIED", False, False, False),
        ("FAILED", "NOT_STARTED", False, False, False),
        ("FAILED", "NOT_STARTED", True, False, True),
        ("FAILED", "RESPONSE_RECEIVED", False, False, False),
        ("INTERACTION_REQUIRED", "UNSPECIFIED", False, False, False),
        ("INTERACTION_REQUIRED", "NOT_STARTED", False, False, False),
        ("INTERACTION_REQUIRED", "RESPONSE_RECEIVED", False, False, False),
        ("UNCERTAIN", "MAYBE_SENT", False, False, False),
        ("UNCERTAIN", "RESPONSE_RECEIVED", False, False, False),
    ],
)
def test_sign_result_allows_complete_safe_submission_matrix(
    status_name: str,
    state_name: str,
    retryable: bool,
    verified: bool,
    may_retry: bool,
) -> None:
    submission_state, retry_predicate = _submission_contract()
    status = getattr(SignStatus, status_name, None)
    assert status is not None, f"SignStatus.{status_name} is required"

    result = SignResult(
        status=status,
        message="safe contract combination",
        verified=verified,
        submission_state=getattr(submission_state, state_name),
        retryable=retryable,
    )

    assert retry_predicate(result) is may_retry


@pytest.mark.parametrize(
    ("status_name", "state_name", "retryable", "verified"),
    [
        ("SUCCESS", "RESPONSE_RECEIVED", True, True),
        ("ALREADY_SIGNED", "NOT_STARTED", True, True),
        ("FAILED", "RESPONSE_RECEIVED", True, False),
        ("UNCERTAIN", "MAYBE_SENT", True, False),
        ("FAILED", "MAYBE_SENT", False, False),
        ("UNCERTAIN", "NOT_STARTED", False, False),
        ("SUCCESS", "MAYBE_SENT", False, True),
        ("SUCCESS", "NOT_STARTED", False, True),
        ("UNCERTAIN", "UNSPECIFIED", False, False),
        ("INTERACTION_REQUIRED", "MAYBE_SENT", False, False),
    ],
)
def test_sign_result_rejects_unsafe_submission_combinations(
    status_name: str,
    state_name: str,
    retryable: bool,
    verified: bool,
) -> None:
    submission_state, _retry_predicate = _submission_contract()
    status = getattr(SignStatus, status_name, None)
    assert status is not None, f"SignStatus.{status_name} is required"

    with pytest.raises(ValidationError):
        SignResult(
            status=status,
            message="unsafe contract combination",
            verified=verified,
            submission_state=getattr(submission_state, state_name),
            retryable=retryable,
        )


@pytest.mark.asyncio
async def test_plugin_sdk_v1_defaults_deprecated_session_check_to_unknown() -> None:
    result = await MinimalPlugin().check_session(
        PluginContext(account_id="account-1", account_label="Minimal")
    )

    assert result.state is SessionState.UNKNOWN
    assert "validated when the plugin executes" in result.message


def test_plugin_context_marks_uninjected_http_field_as_deprecated() -> None:
    field = PluginContext.__dataclass_fields__["http"]

    assert "never injected" in field.metadata["deprecated"]
