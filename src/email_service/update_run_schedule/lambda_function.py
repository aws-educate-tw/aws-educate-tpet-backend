import datetime
import json
import logging
import os
import re
from typing import Any

import boto3
import scheduler
from email_repository import EmailRepository
from error_code_enum import SystemErrorCode, ValidationErrorCode
from run_repository import RunRepository
from run_status_enum import RunStatus
from run_type_enum import RunType
from time_util import get_current_utc_time, parse_iso8601_to_datetime
from validation_exceptions import ApiError, ValidationError, ValidationErrorCollector

# Set up logging
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# Get environment variables
AUTO_RESUME_AURORA_LAMBDA_NAME = os.getenv("AUTO_RESUME_AURORA_LAMBDA_NAME")
DISPATCH_SCHEDULED_RUN_LAMBDA_NAME = os.getenv("DISPATCH_SCHEDULED_RUN_LAMBDA_NAME")

# The statuses a scheduled run can be changed to through this API
SUPPORTED_STATUS_TRANSITIONS = (RunStatus.CANCELED.value, RunStatus.SENDING.value)

# The same scheduled_at rules as POST /send-email (validate_input)
ISO8601_UTC_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
MINIMUM_SCHEDULE_LEAD_MINUTES = 10
MINIMUM_SCHEDULE_LEAD_TIME = datetime.timedelta(minutes=MINIMUM_SCHEDULE_LEAD_MINUTES)

# Initialize clients and repositories
lambda_client = boto3.client("lambda")
run_repository = RunRepository()
email_repository = EmailRepository()


class ErrorResponder:
    """A helper class to create standardized error responses with a request ID."""

    def __init__(self, request_id: str):
        self._request_id = request_id

    def create_error_response(
        self,
        status_code: int,
        message: str,
        error_code: str | SystemErrorCode | ValidationErrorCode | None = None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Creates a standardized error response."""
        error_body = {
            "message": f"{message}, Request ID: {self._request_id}",
            "request_id": self._request_id,
        }

        if error_code:
            # Convert enum to string if needed
            error_code_str = (
                error_code.value
                if isinstance(error_code, SystemErrorCode | ValidationErrorCode)
                else error_code
            )
            error_body["error_code"] = error_code_str

        if details:
            error_body["details"] = details

        return {
            "statusCode": status_code,
            "body": json.dumps(error_body),
            "headers": {"Content-Type": "application/json"},
        }


def ensure_db_ready() -> None:
    """Sync invoke auto_resume Lambda to ensure Aurora is awake before DB access."""
    logger.info("Start invoke auto_resume Lambda to ensure Aurora is awake.")
    response = lambda_client.invoke(
        FunctionName=AUTO_RESUME_AURORA_LAMBDA_NAME,
        InvocationType="RequestResponse",
        Payload=b"{}",
    )
    if response["StatusCode"] != 200 or "FunctionError" in response:
        logger.error("auto_resume invocation failed: %s", response)
        raise RuntimeError("Database wake-up failed")


def parse_request_body(event: dict[str, Any]) -> tuple[Any, Any]:
    """
    Get scheduled_at and status from the request body. Exactly one of them
    must be given, and status can only be CANCELED or SENDING.

    :param event: API Gateway proxy event
    :return: scheduled_at and status, one of which is None
    """
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError as e:
        raise ValidationError(
            "Request body must be valid JSON", ValidationErrorCode.INVALID_PATCH_BODY
        ) from e

    if not isinstance(body, dict):
        raise ValidationError(
            "Request body must be a JSON object", ValidationErrorCode.INVALID_PATCH_BODY
        )

    scheduled_at = body.get("scheduled_at")
    status = body.get("status")

    if (scheduled_at is None) == (status is None):
        raise ValidationError(
            "Request body must contain either scheduled_at or status, but not both",
            ValidationErrorCode.INVALID_PATCH_BODY,
        )

    if status is not None and status not in SUPPORTED_STATUS_TRANSITIONS:
        raise ValidationError(
            f"status can only be changed to {' or '.join(SUPPORTED_STATUS_TRANSITIONS)}",
            ValidationErrorCode.UNSUPPORTED_STATUS_TRANSITION,
            details={"status": status},
        )

    return scheduled_at, status


def validate_iso8601(date_string: Any) -> bool:
    """Validate if a value is an ISO 8601 UTC string (YYYY-MM-DDTHH:MM:SSZ)."""
    if not isinstance(date_string, str) or not ISO8601_UTC_PATTERN.fullmatch(
        date_string
    ):
        return False

    try:
        parse_iso8601_to_datetime(date_string)
        return True
    except ValueError:
        return False


def validate_scheduled_at(
    scheduled_at: Any,
    run_type: str,
    registration_deadline: Any,
    error_collector: ValidationErrorCollector,
    current_time: datetime.datetime | None = None,
) -> None:
    """Validate an optional scheduled send time."""
    if scheduled_at is None:
        return

    details = {"scheduled_at": scheduled_at}

    if run_type == RunType.WEBHOOK.value:
        error_collector.add_error(
            message="scheduled_at is not allowed for WEBHOOK run_type",
            error_code=ValidationErrorCode.SCHEDULED_AT_NOT_ALLOWED_FOR_WEBHOOK,
            details=details,
        )
        return

    if not validate_iso8601(scheduled_at):
        error_collector.add_error(
            message="scheduled_at must use ISO 8601 UTC format YYYY-MM-DDTHH:MM:SSZ",
            error_code=ValidationErrorCode.INVALID_SCHEDULED_AT,
            details=details,
        )
        return

    scheduled_dt = parse_iso8601_to_datetime(scheduled_at)
    now = current_time or parse_iso8601_to_datetime(get_current_utc_time())

    if scheduled_dt <= now:
        error_collector.add_error(
            message="scheduled_at must be in the future",
            error_code=ValidationErrorCode.SCHEDULED_AT_PASSED,
            details=details,
        )
        return

    if scheduled_dt < now + MINIMUM_SCHEDULE_LEAD_TIME:
        error_collector.add_error(
            message=(
                f"scheduled_at must be at least {MINIMUM_SCHEDULE_LEAD_MINUTES} "
                "minutes in the future"
            ),
            error_code=ValidationErrorCode.SCHEDULED_AT_TOO_SOON,
            details=details,
        )
        return

    if (
        run_type == RunType.RSVP.value
        and validate_iso8601(registration_deadline)
        and scheduled_dt > parse_iso8601_to_datetime(registration_deadline)
    ):
        error_collector.add_error(
            message="scheduled_at must not be later than registration_deadline",
            error_code=ValidationErrorCode.SCHEDULED_AT_AFTER_REGISTRATION_DEADLINE,
            details={
                **details,
                "registration_deadline": registration_deadline,
            },
        )


def run_not_scheduled_error(run_id: str, status: str | None = None) -> ApiError:
    """
    The error for a run that isn't SCHEDULED, or stopped being SCHEDULED while
    this request was changing it.

    :param run_id: The ID of the run
    :param status: The run's current status, if known
    :return: A 409 RUN_NOT_SCHEDULED error
    """
    if status is None:
        return ApiError(
            409,
            f"Run {run_id} is no longer SCHEDULED",
            ValidationErrorCode.RUN_NOT_SCHEDULED,
        )
    return ApiError(
        409,
        f"Run {run_id} is {status}, only SCHEDULED runs can be changed",
        ValidationErrorCode.RUN_NOT_SCHEDULED,
        details={"status": status},
    )


def get_scheduled_run(run_id: str | None) -> dict:
    """
    Get a run whose schedule can still be changed.

    A SCHEDULED run without schedule_arn is still being created: create_email
    saves all its emails before it creates the schedule and stores the ARN, so
    changing the run now would miss the emails saved afterwards.

    :param run_id: The ID of the run
    :return: The run's schedule fields
    """
    run = run_repository.get_run_schedule(run_id) if run_id else None
    if run is None:
        raise ApiError(
            404, f"Run with ID {run_id} not found", ValidationErrorCode.RUN_NOT_FOUND
        )

    if run["status"] != RunStatus.SCHEDULED.value:
        raise run_not_scheduled_error(run_id, run["status"])

    if not run["schedule_arn"]:
        raise ApiError(
            409,
            f"Run {run_id} is still being scheduled, please try again later",
            ValidationErrorCode.SCHEDULE_NOT_READY,
        )

    return run


def reschedule_run(run_id: str, run: dict, scheduled_at: Any) -> None:
    """
    Move a scheduled run to a new send time.

    The new time is only committed after the schedule has been updated, so if
    the Scheduler fails nothing has changed. Until then the run is locked: when
    two requests reschedule it at the same time, the second one waits for the
    first, so the run and its schedule end up with the same time.

    If the commit itself fails, the schedule has the new time but the run still
    has the old one. Sending the same request again fixes that.

    :param run_id: The ID of the run
    :param run: The run's schedule fields
    :param scheduled_at: The new send time from the request body
    """
    error_collector = ValidationErrorCollector()
    validate_scheduled_at(
        scheduled_at=scheduled_at,
        run_type=run["run_type"],
        registration_deadline=run["registration_deadline"],
        error_collector=error_collector,
    )
    error_collector.raise_if_has_errors()

    with run_repository.transaction() as transaction_id:
        if not run_repository.update_scheduled_at(run_id, scheduled_at, transaction_id):
            raise run_not_scheduled_error(run_id)

        try:
            scheduler.reschedule(run["schedule_arn"], scheduled_at)
        except Exception as e:
            logger.error("Failed to update schedule %s: %s", run["schedule_arn"], e)
            raise ApiError(
                500, "Failed to update the schedule", SystemErrorCode.SCHEDULER_ERROR
            ) from e


def cancel_run(run_id: str, run: dict) -> None:
    """
    Cancel a scheduled run and its SCHEDULED emails, then delete its schedule.

    The run and its emails are canceled in one transaction, so if either update
    fails the run is still SCHEDULED and can be canceled again.

    :param run_id: The ID of the run
    :param run: The run's schedule fields
    """
    with run_repository.transaction() as transaction_id:
        if not run_repository.cancel_run(run_id, transaction_id):
            raise run_not_scheduled_error(run_id)
        email_repository.cancel_scheduled_emails(run_id, transaction_id)

    delete_schedule(run["schedule_arn"])


def send_run_now(run_id: str, run: dict) -> None:
    """
    Send a scheduled run now: mark it SENDING, invoke dispatch_scheduled_run,
    then delete its schedule.

    If the invoke fails, the schedule is kept and the run goes back to
    SCHEDULED, so it can be sent now again or canceled, and is otherwise still
    sent at its original time. A run that can't go back stays SENDING, and its
    schedule still sends it at its original time, because
    dispatch_scheduled_run continues a SENDING run.

    :param run_id: The ID of the run
    :param run: The run's schedule fields
    """
    if not run_repository.claim_scheduled_run(run_id):
        raise run_not_scheduled_error(run_id)

    try:
        invoke_dispatch(run_id)
    except Exception as e:
        logger.error(
            "Failed to invoke dispatch_scheduled_run for run %s, keeping its schedule: %s",
            run_id,
            e,
        )
        if revert_run_to_scheduled(run_id):
            message = "Failed to start sending the run, it is still scheduled, please try again"
        else:
            message = "Failed to start sending the run, it will be sent at its scheduled time instead"
        raise ApiError(500, message, SystemErrorCode.INTERNAL_SERVER_ERROR) from e

    delete_schedule(run["schedule_arn"])


def invoke_dispatch(run_id: str) -> None:
    """
    Invoke dispatch_scheduled_run asynchronously, so the request doesn't wait
    for every email to be queued (API Gateway times out after 29 seconds).

    :param run_id: The ID of the run to dispatch
    """
    response = lambda_client.invoke(
        FunctionName=DISPATCH_SCHEDULED_RUN_LAMBDA_NAME,
        InvocationType="Event",
        Payload=json.dumps({"run_id": run_id}).encode(),
    )
    if response["StatusCode"] != 202:
        raise RuntimeError(f"dispatch_scheduled_run invocation failed: {response}")


def revert_run_to_scheduled(run_id: str) -> bool:
    """
    Move a run back to SCHEDULED after dispatch_scheduled_run couldn't be
    started. A failure is only logged: the run then stays SENDING, and its
    schedule still sends it at its original time.

    :param run_id: The ID of the run
    :return: True if the run is SCHEDULED again, False if it stays SENDING
    """
    try:
        reverted = run_repository.revert_run_to_scheduled(run_id)
    except Exception as e:
        logger.error("Failed to move run %s back to SCHEDULED: %s", run_id, e)
        return False

    if not reverted:
        logger.info(
            "Run %s has reached its scheduled time, leaving it SENDING for its schedule",
            run_id,
        )
    return reverted


def delete_schedule(schedule_arn: str) -> None:
    """
    Delete the schedule of a run that was canceled or sent now.

    The run has already been changed, so a failure is only logged and the
    request still succeeds. A schedule left behind does no harm: when it fires,
    dispatch_scheduled_run skips a CANCELED run and continues a SENDING one,
    which normally has nothing left to send, and the schedule then deletes
    itself (ActionAfterCompletion is DELETE).

    :param schedule_arn: The ARN of the run's schedule
    """
    try:
        if not scheduler.delete_schedule(schedule_arn):
            logger.info("Schedule %s no longer exists", schedule_arn)
    except Exception as e:
        logger.error("Failed to delete schedule %s: %s", schedule_arn, e)


def build_run_response(run: dict) -> dict[str, Any]:
    """
    Return the run in the same shape as GET /runs/{run_id}.

    :param run: The run read from the database
    :return: API Gateway proxy response
    """
    for count_field in (
        "failed_email_count",
        "expected_email_send_count",
        "success_email_count",
    ):
        run[count_field] = int(run.get(count_field, 0) or 0)

    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(run),
    }


def lambda_handler(event: dict[str, Any], context) -> dict[str, Any]:
    """
    Lambda handler for PATCH /runs/{run_id}/schedule.

    Reschedules a scheduled run when the body has scheduled_at, cancels it with
    {"status": "CANCELED"} and sends it now with {"status": "SENDING"}.

    :param event: API Gateway proxy event or a prewarm request
    :param context: Lambda context
    :return: API Gateway proxy response with the updated run
    """
    aws_request_id = getattr(context, "aws_request_id", None)
    error_responder = ErrorResponder(aws_request_id)

    if event.get("action") == "PREWARM":
        logger.info(
            "Received a prewarm request. Skipping business logic. Request ID: %s",
            aws_request_id,
        )
        return {"statusCode": 200, "body": "Successfully warmed up"}

    run_id = (event.get("pathParameters") or {}).get("run_id")
    logger.info(
        "Received request to update the schedule of run %s. Request ID: %s",
        run_id,
        aws_request_id,
    )

    try:
        scheduled_at, status = parse_request_body(event)
        ensure_db_ready()
        run = get_scheduled_run(run_id)

        if scheduled_at is not None:
            reschedule_run(run_id, run, scheduled_at)
        elif status == RunStatus.CANCELED.value:
            cancel_run(run_id, run)
        else:
            send_run_now(run_id, run)

        # get_run_by_id returns None on a database error as well
        updated_run = run_repository.get_run_by_id(run_id)
        if updated_run is None:
            raise RuntimeError(f"Failed to read run {run_id} after the update")

        return build_run_response(updated_run)

    except ValidationError as e:
        logger.error(
            "Validation error - Request ID: %s, Error code: %s, Message: %s, Details: %s",
            aws_request_id,
            e.error_code,
            e.message,
            e.details,
        )
        return error_responder.create_error_response(
            400, e.message, e.error_code, e.details
        )

    except ApiError as e:
        logger.error(
            "Request failed with %s: %s, details: %s. Request ID: %s",
            e.error_code,
            e.message,
            e.details,
            aws_request_id,
        )
        return error_responder.create_error_response(
            e.status_code, e.message, e.error_code, e.details
        )

    except Exception as e:
        logger.error(
            "Unexpected error: %s. Request ID: %s", e, aws_request_id, exc_info=True
        )
        return error_responder.create_error_response(
            500,
            "An unexpected error occurred. Please try again later or contact support",
            SystemErrorCode.INTERNAL_SERVER_ERROR,
        )
