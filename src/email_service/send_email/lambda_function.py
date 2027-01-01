import json  # Added for parsing JSON strings
import logging
import os
import re

from email_repository import EmailRepository
from run_repository import RunRepository
from s3 import read_html_template_file_from_s3
from ses import send_email
from sqs import delete_sqs_message, get_sqs_message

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


def _start_tracking(run, email, row, cc, bcc) -> tuple[str | None, str | None]:
    """Only explicitly opted-in HTML runs with one destination are eligible."""
    configuration_set = os.getenv("SES_TRACKING_CONFIGURATION_SET", "").strip()
    try:
        days = int(os.getenv("OPEN_TRACKING_RETENTION_DAYS", "0"))
    except ValueError:
        days = 0
    recipient = email["recipient_email"]
    if (
        not configuration_set
        or days <= 60
        or run.get("track_opens") is not True
        or run.get("run_type") not in ("EMAIL", "RSVP")
        or cc
        or bcc
        or row.get("Email") != recipient
        or not re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+", recipient)
    ):
        return None, None

    tracking_id = email_repository.start_send_attempt(
        email["run_id"], email["email_id"], days
    )
    return tracking_id, configuration_set


def process_email(email_data: dict) -> None:
    """
    Process email sending for a given email record.

    :param email_data: Dictionary containing complete email data including recipient and template information
    """
    recipient_email = email_data.get("recipient_email")
    email_id = email_data.get("email_id")
    run_id = email_data.get("run_id")

    logger.info("Ensuring database is awake before processing email %s", email_id)

    if not re.match(r"[^@]+@[^@]+\.[^@]+", recipient_email):
        logger.warning("Invalid email address")
        email_repository.update_email_status(
            run_id=run_id, email_id=email_id, status="FAILED"
        )
        run_repository.increment_failed_email_count(run_id)
        run_repository.finalize_run_status_if_complete(run_id)
        return

    try:
        # Get template and attachment files stored on the run by upsert_run,
        # so no user access token is needed (e.g. for scheduled runs)
        run_files = run_repository.get_run_files(run_id)
        if not run_files:
            raise ValueError(f"Run with ID {run_id} not found.")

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

        tracking_id, configuration_set = _start_tracking(
            run_files, email_data, row_data, cc_list, bcc_list
        )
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
            tracking_id=tracking_id,
            configuration_set=configuration_set,
        )
        if tracking_id:
            if status == "PENDING":
                # SES may have accepted this request. Leave reconciliation to its events.
                return
            try:
                email_repository.finish_send_attempt(tracking_id, message_id)
            except Exception:
                # A database error must not trigger redelivery after SES acceptance.
                logger.error("Could not persist tracked send result (%s)", status)
            return

        email_repository.update_email_status(
            run_id=run_id, email_id=email_id, status=status
        )
        if status == "SUCCESS":
            run_repository.increment_success_email_count(run_id)
        else:
            run_repository.increment_failed_email_count(run_id)
    except Exception as e:
        logger.error("Error processing email (%s)", type(e).__name__)
        email_repository.update_email_status(
            run_id=run_id, email_id=email_id, status="FAILED"
        )
        run_repository.increment_failed_email_count(run_id)
        run_repository.finalize_run_status_if_complete(run_id)
        raise

    run_repository.finalize_run_status_if_complete(run_id)


def lambda_handler(event, context):
    """
    AWS Lambda handler function to process SQS messages for sending emails.

    :param event: The event data from SQS
    :param context: The runtime information of the Lambda function
    """
    # Identify if the incoming event is a prewarm request
    if event.get("action") == "PREWARM":
        logger.info("Received a prewarm request. Skipping business logic.")
        return {"statusCode": 200, "body": "Successfully warmed up"}

    for record in event["Records"]:
        try:
            sqs_message = get_sqs_message(record)

            # Process the email
            process_email(sqs_message)

            logger.info(
                "Successfully processed email for run_id: %s", sqs_message.get("run_id")
            )

        except Exception as e:
            logger.error("Error processing message (%s)", type(e).__name__)
            raise
        finally:
            if SEND_EMAIL_SQS_QUEUE_URL:
                try:
                    delete_sqs_message(
                        SEND_EMAIL_SQS_QUEUE_URL,
                        sqs_message["receipt_handle"],
                    )
                    logger.info("Deleted message from SQS")
                except Exception as e:
                    logger.error("Error deleting SQS message (%s)", type(e).__name__)
            else:
                logger.error(
                    "SQS_QUEUE_URL is not available: %s", SEND_EMAIL_SQS_QUEUE_URL
                )
