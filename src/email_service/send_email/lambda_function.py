import json
import logging
import os
import re
from hashlib import sha256

from email_repository import EmailRepository
from run_repository import RunRepository
from s3 import read_html_template_file_from_s3
from ses import send_email
from sqs import enqueue_send_result, parse_send_result

# Set up logging
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# Get environment variables
SEND_EMAIL_SQS_QUEUE_URL = os.getenv("SEND_EMAIL_SQS_QUEUE_URL")
BUCKET_NAME = os.getenv("BUCKET_NAME")
ENVIRONMENT = os.environ.get("ENVIRONMENT")
DOMAIN_NAME = os.getenv("DOMAIN_NAME")

# Initialize clients and services
email_repository = EmailRepository()
run_repository = RunRepository()


def _parse_json_field(json_string, default_value=None, field_name="field"):
    """Helper to parse JSON string fields from SQS message."""
    if isinstance(json_string, list | dict):  # Already parsed
        return json_string
    if isinstance(json_string, str):
        try:
            return json.loads(json_string)
        except json.JSONDecodeError:
            logger.warning("Could not parse JSON for %s", field_name)
            return default_value
    if json_string is not None:
        logger.warning("Unexpected type for %s", field_name)
    return default_value


def _tracking_settings(run, email, row, cc, bcc) -> tuple[int, str | None]:
    """Only explicitly opted-in HTML runs with one destination are eligible."""
    configuration_set = os.getenv("SES_TRACKING_CONFIGURATION_SET", "").strip()
    try:
        days = int(os.getenv("OPEN_TRACKING_RETENTION_DAYS", "0"))
    except ValueError:
        days = 0
    recipient = email["recipient_email"]
    preview = ENVIRONMENT == "preview"
    if (
        not configuration_set
        or days <= 60
        or run.get("track_opens") is not True
        or run.get("run_type") not in ("EMAIL", "RSVP")
        or cc
        or bcc
        or not isinstance(row.get("Email"), str)
        or row["Email"].casefold() != recipient.casefold()
        or not re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+", recipient)
    ):
        return 0, None
    if preview and (
        run["run_type"] != "EMAIL"
        or not isinstance(run.get("tracking_mailbox"), str)
        or run["tracking_mailbox"].casefold() != recipient.casefold()
    ):
        return 0, None
    return days, configuration_set


def _reject_email(run_id: str, email_id: str):
    email_repository.update_email_status(
        run_id=run_id, email_id=email_id, status="FAILED"
    )
    run_repository.increment_failed_email_count(run_id)
    run_repository.finalize_run_status_if_complete(run_id)


def process_email(email_data: dict, sqs_message_id: str) -> None:
    recipient_email = email_data.get("recipient_email")
    email_id = email_data["email_id"]
    run_id = email_data["run_id"]

    # The envelope ID survives SQS redelivery. A deliberate resend gets a new ID.
    tracking_id = sha256(sqs_message_id.encode()).hexdigest()[:32]
    run_files = run_repository.get_run_files(run_id, tracking_id)
    if not run_files:
        raise ValueError("No matching run")
    # Check even when new tracking is paused. An ambiguous attempt must never
    # fall through to an untracked send. Leave unresolved retries for the DLQ.
    if run_files.get("prior_attempt") == "PENDING":
        raise RuntimeError("Earlier send outcome is still pending")
    if run_files.get("prior_attempt"):
        return

    if not recipient_email or not re.match(r"[^@]+@[^@]+\.[^@]+", recipient_email):
        logger.warning("Invalid email address")
        _reject_email(run_id, email_id)
        return

    try:
        template_content = read_html_template_file_from_s3(
            bucket=BUCKET_NAME,
            template_file_s3_key=run_files["template_file"]["s3_object_key"],
        )

        # Parse JSON string fields from SQS message
        row_data = _parse_json_field(
            email_data.get("row_data"), default_value={}, field_name="row_data"
        )
        cc_list = _parse_json_field(email_data.get("cc") or [], field_name="cc")
        bcc_list = _parse_json_field(email_data.get("bcc") or [], field_name="bcc")
        if not isinstance(cc_list, list) or not isinstance(bcc_list, list):
            raise ValueError("Invalid copy recipients")

        days, configuration_set = _tracking_settings(
            run_files, email_data, row_data, cc_list, bcc_list
        )
        if (
            ENVIRONMENT == "preview"
            and run_files.get("track_opens")
            and not configuration_set
        ):
            raise ValueError("Ineligible preview tracking request")
    except Exception as exc:
        logger.error("Could not prepare email (%s)", type(exc).__name__)
        _reject_email(run_id, email_id)
        return

    if configuration_set and not email_repository.start_send_attempt(
        run_id, email_id, days, tracking_id
    ):
        # A concurrent delivery won the reservation or the email no longer exists.
        return

    message_id, status = send_email(
        subject=email_data.get("subject"),
        template_content=template_content,
        row=row_data,  # Use parsed row_data
        display_name=email_data.get("display_name"),
        reply_to=email_data.get("reply_to"),
        sender_local_part=email_data.get("sender_local_part"),
        attachment_files=run_files["attachment_files"],
        is_generate_certificate=email_data.get("is_generate_certificate"),
        run_id=run_id,
        cc=cc_list,
        bcc=bcc_list,
        tracking_id=tracking_id if configuration_set else None,
        configuration_set=configuration_set,
    )
    if configuration_set:
        if status == "PENDING":
            # SES may have accepted this request. Await its event without guessing.
            return
        try:
            email_repository.finish_send_attempt(tracking_id, message_id)
        except Exception:
            logger.warning("Deferring tracked result write (%s)", status)
            try:
                enqueue_send_result(SEND_EMAIL_SQS_QUEUE_URL, tracking_id, message_id)
            except Exception:
                # The publish itself may have succeeded. A second DB write is safe.
                logger.error("Result handoff failed, retrying only the DB write")
                email_repository.finish_send_attempt(tracking_id, message_id)
        return

    try:
        email_repository.update_email_status(
            run_id=run_id, email_id=email_id, status=status
        )
        if status == "SUCCESS":
            run_repository.increment_success_email_count(run_id)
        else:
            run_repository.increment_failed_email_count(run_id)
        run_repository.finalize_run_status_if_complete(run_id)
    except Exception as exc:
        # Legacy sends have no durable reservation. Retrying could deliver twice.
        logger.error("Could not save untracked send result (%s)", type(exc).__name__)


def lambda_handler(event, context):
    """SQS deletes successful records and retries only the failed batch items."""
    if event.get("action") == "PREWARM":
        return {"statusCode": 200, "body": "Successfully warmed up"}

    failures = []
    for record in event["Records"]:
        try:
            body = json.loads(record["body"])
            if "action" in body:
                # These retries never reach SES or enqueue another retry.
                email_repository.finish_send_attempt(*parse_send_result(body))
            else:
                process_email(body, record["messageId"])
        except Exception as exc:
            logger.error("Error processing queue record (%s)", type(exc).__name__)
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
