from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

PLUGIN_API_VERSION = 1


class PluginCapability(StrEnum):
    INTERACTIVE_LOGIN = "interactive_login"
    HTTP_SIGN = "http_sign"
    BROWSER_SIGN = "browser_sign"
    BROWSER_FALLBACK = "browser_fallback"


class SessionState(StrEnum):
    VALID = "valid"
    EXPIRED = "expired"
    INTERACTION_REQUIRED = "interaction_required"
    UNKNOWN = "unknown"


class SignStatus(StrEnum):
    SUCCESS = "success"
    ALREADY_SIGNED = "already_signed"
    FAILED = "failed"
    INTERACTION_REQUIRED = "interaction_required"
    UNCERTAIN = "uncertain"


class SubmissionState(StrEnum):
    UNSPECIFIED = "unspecified"
    NOT_STARTED = "not_started"
    MAYBE_SENT = "maybe_sent"
    RESPONSE_RECEIVED = "response_received"


class BrowserTransientReadError(RuntimeError):
    """A browser-owned document node changed before its text could be read."""

    def __init__(
        self,
        message: str,
        *,
        stage: str = "read",
        timeout_ms: int | None = None,
    ) -> None:
        super().__init__(message)
        self.stage = stage
        self.timeout_ms = timeout_ms


class BrowserPostError(RuntimeError):
    """A form POST failed with a known or conservatively classified send boundary."""

    def __init__(
        self,
        message: str,
        *,
        phase: str,
        submission_state: SubmissionState,
        retryable: bool,
        timings_ms: Mapping[str, int] | None = None,
    ) -> None:
        if submission_state not in {
            SubmissionState.NOT_STARTED,
            SubmissionState.MAYBE_SENT,
        }:
            raise ValueError("BrowserPostError requires a pre/body-unknown send boundary.")
        if retryable != (submission_state is SubmissionState.NOT_STARTED):
            raise ValueError(
                "BrowserPostError is retryable only when submission is known not to have started."
            )
        super().__init__(message)
        self.phase = phase
        self.submission_state = submission_state
        self.retryable = retryable
        self.timings_ms = dict(timings_ms or {})


class PluginManifest(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    name: str
    version: str
    api_version: int = PLUGIN_API_VERSION
    description: str = ""
    domains: list[str] = Field(default_factory=list)
    login_url: str | None = None
    login_success_selectors: tuple[str, ...] = ()
    login_cookie_name_suffixes: tuple[str, ...] = ()
    capabilities: set[PluginCapability] = Field(default_factory=set)
    settings_schema: dict[str, Any] = Field(default_factory=dict)


class SessionResult(BaseModel):
    state: SessionState
    message: str = ""


class SignResult(BaseModel):
    status: SignStatus
    message: str
    verified: bool = False
    details: dict[str, Any] = Field(default_factory=dict)
    plugin_id: str | None = None
    account_id: str | None = None
    executed_at: datetime | None = None
    duration_ms: int | None = None
    submission_state: SubmissionState = SubmissionState.UNSPECIFIED
    retryable: bool = False

    @model_validator(mode="after")
    def require_verified_status_consistency(self) -> SignResult:
        expected = self.status in {SignStatus.SUCCESS, SignStatus.ALREADY_SIGNED}
        if self.verified is not expected:
            raise ValueError(
                "verified must be true only for success or already-signed results"
            )
        allowed_states = {
            SignStatus.SUCCESS: {
                SubmissionState.UNSPECIFIED,
                SubmissionState.RESPONSE_RECEIVED,
            },
            SignStatus.ALREADY_SIGNED: {
                SubmissionState.UNSPECIFIED,
                SubmissionState.NOT_STARTED,
                SubmissionState.MAYBE_SENT,
                SubmissionState.RESPONSE_RECEIVED,
            },
            SignStatus.FAILED: {
                SubmissionState.UNSPECIFIED,
                SubmissionState.NOT_STARTED,
                SubmissionState.RESPONSE_RECEIVED,
            },
            SignStatus.INTERACTION_REQUIRED: {
                SubmissionState.UNSPECIFIED,
                SubmissionState.NOT_STARTED,
                SubmissionState.RESPONSE_RECEIVED,
            },
            SignStatus.UNCERTAIN: {
                SubmissionState.MAYBE_SENT,
                SubmissionState.RESPONSE_RECEIVED,
            },
        }
        if self.submission_state not in allowed_states[self.status]:
            raise ValueError(
                f"{self.status.value} cannot use submission state "
                f"{self.submission_state.value}"
            )
        if self.retryable and not (
            self.status is SignStatus.FAILED
            and self.submission_state is SubmissionState.NOT_STARTED
            and not self.verified
        ):
            raise ValueError(
                "retryable is allowed only for an unverified failed result "
                "whose submission has not started"
            )
        return self

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> Self:
        """Copy this result without allowing updates to bypass its invariants."""
        candidate = super().model_copy(update=update, deep=deep)
        return type(self).model_validate(candidate.model_dump(round_trip=True))


@dataclass(frozen=True, slots=True)
class BrowserResponse:
    """Small, serializable response returned by browser-origin HTTP requests."""

    status: int
    url: str
    text: str
    phase: str = "body_received"
    timings_ms: dict[str, int] = field(default_factory=dict)


def sign_result_may_retry(result: SignResult) -> bool:
    """Return the sole automatic-retry decision for one plugin result."""

    return (
        result.status is SignStatus.FAILED
        and result.submission_state is SubmissionState.NOT_STARTED
        and result.retryable
        and not result.verified
    )


class SecretAccessor(Protocol):
    """Account-scoped secret access exposed to one plugin execution."""

    def get(self, name: str) -> str:
        ...

    def names(self) -> list[str]:
        ...


class BrowserAutomation(Protocol):
    """Small browser surface supplied by core to browser-based sign-in plugins."""

    async def goto(self, url: str, *, referrer: str | None = None) -> int | None:
        ...

    async def input_value(self, selector: str) -> str | None:
        ...

    async def text_content(self, selector: str) -> str | None:
        ...

    async def body_text(self) -> str:
        """Return normalized body text or raise ``BrowserTransientReadError``."""
        ...

    async def html_content(self) -> str:
        ...

    async def click(self, selector: str) -> bool:
        """Click one plugin-owned selector and report whether it was actionable."""
        ...

    async def post_form(
        self,
        url: str,
        data: Mapping[str, str],
    ) -> BrowserResponse:
        ...

    async def post_json(
        self,
        url: str,
        data: Mapping[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> BrowserResponse:
        """POST JSON through the browser context without rendering a site page."""
        ...

    async def storage_value(self, origin: str, key: str) -> Any | None:
        """Read one restored localStorage entry or IndexedDB record."""
        ...

    async def write_storage_value(self, key: str, value: Any) -> bool:
        """Replace one localStorage entry or IndexedDB record on the current origin."""
        ...


class EmptySecretAccessor:
    def get(self, name: str) -> str:
        raise LookupError(f"No account secret is available: {name}")

    def names(self) -> list[str]:
        return []


@dataclass(slots=True)
class PluginContext:
    """Capabilities supplied by core; concrete services will be added incrementally."""

    account_id: str
    account_label: str
    settings: Mapping[str, Any] = field(default_factory=dict)
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("autosign.plugin"))
    http: Any | None = field(
        default=None,
        metadata={"deprecated": "Reserved in SDK v1; it was never injected by AutoSign."},
    )
    browser: BrowserAutomation | None = None
    secrets: SecretAccessor = field(default_factory=EmptySecretAccessor, repr=False)


class AutoSignPlugin(ABC):
    manifest: PluginManifest

    async def check_session(self, context: PluginContext) -> SessionResult:
        """Deprecated SDK v1 hook; execution validates sessions inside ``sign()``."""
        return SessionResult(
            state=SessionState.UNKNOWN,
            message="The session is validated when the plugin executes.",
        )

    @abstractmethod
    async def sign(self, context: PluginContext) -> SignResult:
        """Execute and verify one account-level sign-in task."""
