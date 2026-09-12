from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

import autosign.plugin_sdk as plugin_sdk
from autosign.core.account_operations import AccountOperationRejectedError
from autosign.core.db import Database, Schedule
from autosign.core.services.accounts import AccountService
from autosign.core.services.schedules import ScheduleCoordinator, ScheduleService
from autosign.plugin_sdk import SignResult, SignStatus


def _submission_state():
    state = getattr(plugin_sdk, "SubmissionState", None)
    assert state is not None, "SubmissionState is required by the retry contract"
    return state


def create_schedule(tmp_path: Path) -> tuple[Database, ScheduleService, str]:
    database = Database(f"sqlite:///{(tmp_path / 'schedule.db').as_posix()}")
    database.migrate()
    account = AccountService(database).create(
        plugin_id="demo",
        label="计划测试",
        enabled=True,
        settings={},
    )
    service = ScheduleService(database, random_source=random.Random(0))
    service.upsert(
        account.id,
        enabled=True,
        daily_time="08:00",
        timezone="Asia/Shanghai",
        jitter_minutes=15,
        max_retries=2,
        retry_delay_minutes=5,
    )
    return database, service, account.id


def test_due_schedule_is_claimed_once_and_advanced(tmp_path: Path) -> None:
    database, service, account_id = create_schedule(tmp_path)
    now = datetime.now(UTC)
    with database.session() as session:
        schedule = session.scalar(select(Schedule).where(Schedule.account_id == account_id))
        assert schedule is not None
        schedule.next_run_at = now - timedelta(minutes=1)
        session.commit()

    claimed = service.claim_due(now)
    assert len(claimed) == 1
    assert claimed[0].account_id == account_id
    assert claimed[0].next_run_at is not None
    assert claimed[0].next_run_at > now
    assert service.claim_due(now) == []


@pytest.mark.asyncio
async def test_failed_schedule_retries_then_stops_on_success(tmp_path: Path) -> None:
    _, service, account_id = create_schedule(tmp_path)
    schedule = service.get_for_account(account_id)
    assert schedule is not None
    schedule = replace(schedule, retry_delay_minutes=0)
    attempts: list[int] = []

    async def execute(_account_id: str, trigger: str, attempt: int) -> SignResult:
        attempts.append(attempt)
        status = SignStatus.FAILED if attempt == 1 else SignStatus.SUCCESS
        state = _submission_state()
        return SignResult(
            status=status,
            message=trigger,
            verified=status is SignStatus.SUCCESS,
            submission_state=(
                state.NOT_STARTED if status is SignStatus.FAILED else state.RESPONSE_RECEIVED
            ),
            retryable=status is SignStatus.FAILED,
        )

    coordinator = ScheduleCoordinator(service, execute)
    await coordinator._execute(schedule)

    assert attempts == [1, 2]
    assert service.get_for_account(account_id).last_status == "success"


@pytest.mark.asyncio
async def test_unspecified_failed_schedule_does_not_retry(tmp_path: Path) -> None:
    _, service, account_id = create_schedule(tmp_path)
    schedule = service.get_for_account(account_id)
    assert schedule is not None
    schedule = replace(schedule, retry_delay_minutes=0)
    attempts: list[int] = []

    async def execute(_account_id: str, _trigger: str, attempt: int) -> SignResult:
        attempts.append(attempt)
        return SignResult(
            status=SignStatus.FAILED,
            message="legacy plugin failure without a submit boundary",
            verified=False,
        )

    coordinator = ScheduleCoordinator(service, execute)
    await coordinator._execute(schedule)

    assert attempts == [1]
    assert service.get_for_account(account_id).last_status == "failed"


@pytest.mark.asyncio
async def test_uncertain_schedule_never_retries(tmp_path: Path) -> None:
    _, service, account_id = create_schedule(tmp_path)
    schedule = service.get_for_account(account_id)
    assert schedule is not None
    schedule = replace(schedule, retry_delay_minutes=0)
    uncertain = getattr(SignStatus, "UNCERTAIN", None)
    assert uncertain is not None, "SignStatus.UNCERTAIN is required"
    state = _submission_state()
    attempts: list[int] = []

    async def execute(_account_id: str, _trigger: str, attempt: int) -> SignResult:
        attempts.append(attempt)
        return SignResult(
            status=uncertain,
            message="request may have been sent",
            verified=False,
            submission_state=state.MAYBE_SENT,
            retryable=False,
        )

    coordinator = ScheduleCoordinator(service, execute)
    await coordinator._execute(schedule)

    assert attempts == [1]
    assert service.get_for_account(account_id).last_status == "uncertain"


@pytest.mark.asyncio
async def test_interaction_required_response_never_retries(tmp_path: Path) -> None:
    _, service, account_id = create_schedule(tmp_path)
    schedule = service.get_for_account(account_id)
    assert schedule is not None
    schedule = replace(schedule, retry_delay_minutes=0)
    state = _submission_state()
    attempts: list[int] = []

    async def execute(_account_id: str, _trigger: str, attempt: int) -> SignResult:
        attempts.append(attempt)
        return SignResult(
            status=SignStatus.INTERACTION_REQUIRED,
            message="captcha required after a confirmed response",
            verified=False,
            submission_state=state.RESPONSE_RECEIVED,
            retryable=False,
        )

    coordinator = ScheduleCoordinator(service, execute)
    await coordinator._execute(schedule)

    assert attempts == [1]
    assert service.get_for_account(account_id).last_status == "interaction_required"


@pytest.mark.asyncio
async def test_schedule_aggregates_attempts_under_one_run_id_for_notification(
    tmp_path: Path,
) -> None:
    _, service, account_id = create_schedule(tmp_path)
    schedule = service.get_for_account(account_id)
    assert schedule is not None
    schedule = replace(schedule, retry_delay_minutes=0)
    state = _submission_state()
    annotations: list[tuple[str, dict[str, object]]] = []
    notifications: list[SignResult] = []

    async def execute(_account_id: str, _trigger: str, attempt: int) -> SignResult:
        if attempt == 1:
            return SignResult(
                status=SignStatus.FAILED,
                message="body unavailable before submit",
                verified=False,
                submission_state=state.NOT_STARTED,
                retryable=True,
                details={
                    "attempt": attempt,
                    "execution_record_id": "record-1",
                    "error_type": "BrowserTransientReadError",
                    "stage": "readiness",
                },
            )
        return SignResult(
            status=SignStatus.SUCCESS,
            message="signed",
            verified=True,
            submission_state=state.RESPONSE_RECEIVED,
            retryable=False,
            details={"execution_record_id": "record-2", "attempt": attempt},
        )

    async def notify(_account_id: str, result: SignResult) -> None:
        notifications.append(result)

    def annotate(record_id: str, details: dict[str, object]) -> None:
        annotations.append((record_id, details))

    coordinator = ScheduleCoordinator(
        service,
        execute,
        notify,
        execution_annotator=annotate,
    )
    await coordinator._execute(schedule)

    run_ids = [details["run_id"] for _record_id, details in annotations]
    assert len(set(run_ids)) == 1
    assert {record_id for record_id, _details in annotations} == {"record-1", "record-2"}
    assert len(notifications) == 1
    final = notifications[0]
    assert final.details["run_id"] == run_ids[0]
    assert final.details["attempt_total"] == 2
    assert final.details["previous_attempts"] == [
        {
            "attempt": 1,
            "status": "failed",
            "error_type": "BrowserTransientReadError",
            "stage": "readiness",
        }
    ]


@pytest.mark.asyncio
async def test_schedule_rejected_by_account_deletion_records_failure_without_notification(
    tmp_path: Path,
) -> None:
    _, service, account_id = create_schedule(tmp_path)
    schedule = service.get_for_account(account_id)
    assert schedule is not None
    notifications: list[SignResult] = []

    async def execute(_account_id: str, _trigger: str, _attempt: int) -> SignResult:
        raise AccountOperationRejectedError("account deletion is queued")

    async def notify(_account_id: str, result: SignResult) -> None:
        notifications.append(result)

    coordinator = ScheduleCoordinator(service, execute, notify)
    await coordinator._execute(schedule)

    assert service.get_for_account(account_id).last_status == "failed"
    assert notifications == []
