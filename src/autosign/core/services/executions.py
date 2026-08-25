from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import select

from autosign.core.db import Account, Database, ExecutionRecord
from autosign.core.runner import PluginRunner
from autosign.plugin_sdk import (
    BrowserAutomation,
    BrowserPostError,
    SecretAccessor,
    SignResult,
    SignStatus,
    SubmissionState,
)


@dataclass(frozen=True, slots=True)
class ExecutionView:
    id: str
    account_id: str
    account_label: str
    plugin_id: str
    status: str
    message: str
    verified: bool
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int | None
    details: dict[str, Any]


_SENSITIVE_DETAIL_KEYS = {
    "authorization",
    "cookie",
    "cookies",
    "formhash",
    "password",
    "refresh_token",
    "secret",
    "storage_state",
    "token",
}
_SENSITIVE_DETAIL_KEY_SUFFIXES = (
    "_auth",
    "_cookie",
    "_password",
    "_secret",
    "_token",
)


def _redact_diagnostic_text(value: str, *, limit: int = 1000) -> str:
    redacted = re.sub(
        r"(?i)\b(formhash|token|authorization|cookie|password)\s*[=:]\s*[^\s&;]+",
        r"\1=[redacted]",
        value,
    )
    redacted = re.sub(r"(?i)(https?://[^\s?#]+)[?#][^\s]+", r"\1", redacted)
    return redacted[:limit]


def _sanitize_details(value: Any, *, key: str | None = None) -> Any:
    if key is not None:
        normalized_key = key.lower()
        if normalized_key in _SENSITIVE_DETAIL_KEYS or normalized_key.endswith(
            _SENSITIVE_DETAIL_KEY_SUFFIXES
        ):
            return "[redacted]"
    if isinstance(value, dict):
        return {
            str(item_key): _sanitize_details(item_value, key=str(item_key))
            for item_key, item_value in value.items()
        }
    if isinstance(value, list):
        return [_sanitize_details(item) for item in value]
    if isinstance(value, str):
        if key is not None and key.lower().endswith("url"):
            parsed = urlsplit(value)
            if parsed.scheme in {"http", "https"} and parsed.netloc:
                return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
        return _redact_diagnostic_text(value)
    return value


class ExecutionService:
    def __init__(self, database: Database, runner: PluginRunner) -> None:
        self._database = database
        self._runner = runner
        self._logger = logging.getLogger("autosign.executions")

    async def execute(
        self,
        plugin_id: str,
        *,
        account_id: str,
        account_label: str,
        settings: dict[str, Any],
        secrets: SecretAccessor,
        browser: BrowserAutomation | None = None,
        trigger: str = "manual",
        attempt: int = 1,
    ) -> SignResult:
        started_at = datetime.now(UTC)
        started = perf_counter()
        try:
            result = await self._runner.execute(
                plugin_id,
                account_id=account_id,
                account_label=account_label,
                settings=settings,
                secrets=secrets,
                browser=browser,
            )
        except BrowserPostError as exc:
            status = (
                SignStatus.FAILED
                if exc.submission_state is SubmissionState.NOT_STARTED
                else SignStatus.UNCERTAIN
            )
            result = SignResult(
                status=status,
                message=(
                    "签到提交在请求发出前失败。"
                    if status is SignStatus.FAILED
                    else "签到请求可能已经发出，但未收到完整响应，结果不确定，未重试。"
                ),
                verified=False,
                details={
                    "error_type": type(exc).__name__,
                    "stage": "post_form",
                    "phase": exc.phase,
                    "timings_ms": exc.timings_ms,
                },
                plugin_id=plugin_id,
                account_id=account_id,
                executed_at=datetime.now(UTC),
                duration_ms=round((perf_counter() - started) * 1000),
                submission_state=exc.submission_state,
                retryable=exc.retryable,
            )
        except Exception as exc:
            self._logger.error(
                "Account execution failed for account %s using plugin %s; error_type=%s",
                account_id,
                plugin_id,
                type(exc).__name__,
            )
            result = SignResult(
                status=SignStatus.FAILED,
                message=f"签到执行发生未分类错误（{type(exc).__name__}）。",
                verified=False,
                details={"error_type": type(exc).__name__},
                plugin_id=plugin_id,
                account_id=account_id,
                executed_at=datetime.now(UTC),
                duration_ms=round((perf_counter() - started) * 1000),
            )
        finished_at = result.executed_at or datetime.now(UTC)
        result.message = _redact_diagnostic_text(result.message)
        result.details = {
            **_sanitize_details(result.details),
            "submission_state": result.submission_state.value,
            "retryable": result.retryable,
            "trigger": trigger,
            "attempt": attempt,
        }
        record_id = self._record(
            account_id=account_id,
            result=result,
            started_at=started_at,
            finished_at=finished_at,
        )
        result.details["execution_record_id"] = record_id
        return result

    def list(self, *, account_id: str | None = None, limit: int = 50) -> list[ExecutionView]:
        statement = (
            select(ExecutionRecord, Account)
            .join(Account, ExecutionRecord.account_id == Account.id)
            .order_by(ExecutionRecord.started_at.desc())
            .limit(limit)
        )
        if account_id is not None:
            statement = statement.where(ExecutionRecord.account_id == account_id)
        with self._database.session() as session:
            rows = session.execute(statement).all()
        return [
            ExecutionView(
                id=record.id,
                account_id=record.account_id,
                account_label=account.label,
                plugin_id=account.plugin_id,
                status=record.status,
                message=record.message,
                verified=record.verified,
                started_at=record.started_at,
                finished_at=record.finished_at,
                duration_ms=record.duration_ms,
                details=record.details_json,
            )
            for record, account in rows
        ]

    def _record(
        self,
        *,
        account_id: str,
        result: SignResult,
        started_at: datetime,
        finished_at: datetime,
    ) -> str:
        record = ExecutionRecord(
            account_id=account_id,
            status=result.status.value,
            message=result.message,
            verified=result.verified,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=result.duration_ms,
            details_json=result.details,
        )
        with self._database.session() as session:
            session.add(record)
            session.commit()
            return record.id

    def annotate(self, record_id: str, details: dict[str, Any]) -> None:
        with self._database.session() as session:
            record = session.get(ExecutionRecord, record_id)
            if record is None:
                return
            record.details_json = {**record.details_json, **details}
            session.commit()
