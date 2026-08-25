from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

import autosign.plugin_sdk as plugin_sdk
from autosign.core.db import Database, ExecutionRecord
from autosign.core.services.accounts import AccountService
from autosign.core.services.executions import ExecutionService
from autosign.plugin_sdk import (
    BrowserPostError,
    SignResult,
    SignStatus,
    SubmissionState,
)
from autosign.plugin_sdk.contracts import EmptySecretAccessor


class UncertainRunner:
    async def execute(self, *_args, **_kwargs) -> SignResult:
        submission_state = getattr(plugin_sdk, "SubmissionState", None)
        uncertain = getattr(SignStatus, "UNCERTAIN", None)
        assert submission_state is not None, "SubmissionState is required"
        assert uncertain is not None, "SignStatus.UNCERTAIN is required"
        return SignResult(
            status=uncertain,
            message="complete response body had no recognized result",
            verified=False,
            submission_state=submission_state.RESPONSE_RECEIVED,
            retryable=False,
        )


class PostErrorRunner:
    async def execute(self, *_args, **_kwargs) -> SignResult:
        raise BrowserPostError(
            "response body did not complete",
            phase="headers_received",
            submission_state=SubmissionState.MAYBE_SENT,
            retryable=False,
            timings_ms={"headers": 120},
        )


class SecretErrorRunner:
    async def execute(self, *_args, **_kwargs) -> SignResult:
        raise RuntimeError(
            "https://example.test/plugin.php?formhash=test-only-secret&token=not-stored"
        )


class SensitiveDetailsRunner:
    async def execute(self, *_args, **_kwargs) -> SignResult:
        return SignResult(
            status=SignStatus.FAILED,
            message="failure token=test-only-secret",
            verified=False,
            details={
                "access_token": "test-only-access-token",
                "token": "test-only-secret",
                "token_refreshed": True,
                "response_url": "https://example.test/plugin.php?formhash=not-stored",
            },
        )


@pytest.mark.asyncio
async def test_execution_persists_uncertain_submission_contract_without_new_table(
    tmp_path: Path,
) -> None:
    assert getattr(plugin_sdk, "SubmissionState", None) is not None, (
        "SubmissionState is required"
    )
    assert getattr(SignStatus, "UNCERTAIN", None) is not None, (
        "SignStatus.UNCERTAIN is required"
    )
    database = Database(f"sqlite:///{(tmp_path / 'executions.db').as_posix()}")
    database.migrate()
    account = AccountService(database).create(
        plugin_id="acgrip",
        label="ACGRip test",
        enabled=True,
        settings={},
    )
    service = ExecutionService(database, UncertainRunner())  # type: ignore[arg-type]

    result = await service.execute(
        "acgrip",
        account_id=account.id,
        account_label=account.label,
        settings={},
        secrets=EmptySecretAccessor(),
        trigger="schedule",
        attempt=1,
    )
    record = service.list(account_id=account.id)[0]

    assert result.status.value == "uncertain"
    assert record.status == "uncertain"
    assert record.details["submission_state"] == "response_received"
    assert record.details["retryable"] is False
    assert record.details["trigger"] == "schedule"
    assert record.details["attempt"] == 1
    database.dispose()


def test_execution_list_keeps_legacy_details_without_contract_fields(tmp_path: Path) -> None:
    database = Database(f"sqlite:///{(tmp_path / 'legacy-executions.db').as_posix()}")
    database.migrate()
    account = AccountService(database).create(
        plugin_id="demo",
        label="Legacy execution",
        enabled=True,
        settings={},
    )
    legacy_details = {"trigger": "schedule", "attempt": 1}
    with database.session() as session:
        session.add(
            ExecutionRecord(
                account_id=account.id,
                status="failed",
                message="legacy failure",
                verified=False,
                started_at=datetime.now(UTC),
                finished_at=datetime.now(UTC),
                duration_ms=12,
                details_json=legacy_details,
            )
        )
        session.commit()
    service = ExecutionService(database, UncertainRunner())  # type: ignore[arg-type]

    record = service.list(account_id=account.id)[0]

    assert record.status == "failed"
    assert record.details == legacy_details
    database.dispose()


@pytest.mark.asyncio
async def test_execution_maps_typed_post_error_without_losing_submission_boundary(
    tmp_path: Path,
) -> None:
    database = Database(f"sqlite:///{(tmp_path / 'post-error.db').as_posix()}")
    database.migrate()
    account = AccountService(database).create(
        plugin_id="acgrip",
        label="ACGRip post error",
        enabled=True,
        settings={},
    )
    service = ExecutionService(database, PostErrorRunner())  # type: ignore[arg-type]

    result = await service.execute(
        "acgrip",
        account_id=account.id,
        account_label=account.label,
        settings={},
        secrets=EmptySecretAccessor(),
    )
    record = service.list(account_id=account.id)[0]

    assert result.status is SignStatus.UNCERTAIN
    assert result.submission_state is SubmissionState.MAYBE_SENT
    assert result.retryable is False
    assert record.details["phase"] == "headers_received"
    assert record.details["submission_state"] == "maybe_sent"
    database.dispose()


@pytest.mark.asyncio
async def test_execution_does_not_persist_unknown_exception_text_with_query_secrets(
    tmp_path: Path,
) -> None:
    database = Database(f"sqlite:///{(tmp_path / 'secret-error.db').as_posix()}")
    database.migrate()
    account = AccountService(database).create(
        plugin_id="demo",
        label="Secret error",
        enabled=True,
        settings={},
    )
    service = ExecutionService(database, SecretErrorRunner())  # type: ignore[arg-type]

    result = await service.execute(
        "demo",
        account_id=account.id,
        account_label=account.label,
        settings={},
        secrets=EmptySecretAccessor(),
    )
    record = service.list(account_id=account.id)[0]
    serialized = json.dumps(
        {"message": record.message, "details": record.details},
        ensure_ascii=False,
    )

    assert result.status is SignStatus.FAILED
    assert result.submission_state is SubmissionState.UNSPECIFIED
    assert "test-only-secret" not in serialized
    assert "not-stored" not in serialized
    assert "formhash=" not in serialized
    database.dispose()


@pytest.mark.asyncio
async def test_execution_redacts_plugin_diagnostics_before_history_persistence(
    tmp_path: Path,
) -> None:
    database = Database(f"sqlite:///{(tmp_path / 'sensitive-details.db').as_posix()}")
    database.migrate()
    account = AccountService(database).create(
        plugin_id="demo",
        label="Sensitive details",
        enabled=True,
        settings={},
    )
    service = ExecutionService(database, SensitiveDetailsRunner())  # type: ignore[arg-type]

    await service.execute(
        "demo",
        account_id=account.id,
        account_label=account.label,
        settings={},
        secrets=EmptySecretAccessor(),
    )
    record = service.list(account_id=account.id)[0]

    assert record.details["access_token"] == "[redacted]"
    assert record.details["token"] == "[redacted]"
    assert record.details["token_refreshed"] is True
    assert record.details["response_url"] == "https://example.test/plugin.php"
    assert "test-only-access-token" not in json.dumps(record.details)
    assert "test-only-secret" not in record.message
    database.dispose()
