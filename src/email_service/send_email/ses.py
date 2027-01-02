import logging
import os
import random
import re
import time
from email.mime.application import MIMEApplication
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from certificate_generator import generate_certificate
from email_util import attach_files_to_message, create_email_message
from template_util import replace_placeholders

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

ses_client = boto3.client("ses", region_name="ap-northeast-1")
# SendRawEmail has no idempotency key. A retry with the same tracking tag could
# combine two actual deliveries under one attempt after a lost response.
tracked_ses_client = boto3.client(
    "ses",
    region_name="ap-northeast-1",
    config=Config(retries={"total_max_attempts": 1}),
)


def add_tracking_notice(html: str, days: int) -> str:
    """Put the notice inside full HTML documents as well as template fragments."""
    notice = (
        '<p style="display:block;background:#fff;color:#243447;font-size:14px;line-height:1.5">'
        "TPET open tracking test. This email contains a tracking image. "
        "We record delivery, bounce and image load times to test email tracking. "
        f"Tracking records are retained for {days} days. "
        "An image load cannot confirm that you read the email.</p>"
    )
    body = re.search(r"<body\b[^>]*>", html, flags=re.IGNORECASE)
    index = body.end() if body else 0
    return html[:index] + notice + html[index:]


def send_email_with_backoff_delay(delay_factor=1):
    """Simple delay logic for controlled sending."""
    base_delay = random.uniform(0.5, 1.5)
    delay = delay_factor * base_delay
    logger.info("Delaying for %.2f seconds to avoid throttling.", delay)
    time.sleep(delay)


def send_email(
    subject: str,
    template_content: str,
    row: dict[str, any],
    display_name: str,
    reply_to: str,
    sender_local_part: str,
    attachment_files: list[dict] = None,
    is_generate_certificate: bool = False,
    run_id: str = None,
    cc: list[str] = None,
    bcc: list[str] = None,
    tracking_id: str | None = None,
    configuration_set: str | None = None,
) -> tuple[str | None, str]:
    """Return the SES message ID and the result of this send operation."""
    certificate_path = None
    try:
        template_content = template_content.replace("\r", "")

        recipient_email = row.get("Email")
        if not recipient_email:
            logger.warning("Email address missing from row")
            return None, "FAILED"

        formatted_row = {k: str(v) for k, v in row.items()}
        formatted_content = replace_placeholders(template_content, formatted_row)
        if tracking_id:
            formatted_content = add_tracking_notice(
                formatted_content, int(os.environ["OPEN_TRACKING_RETENTION_DAYS"])
            )

        msg = create_email_message(
            subject,
            formatted_content,
            recipient_email,
            display_name,
            reply_to,
            cc,
            bcc,
            sender_local_part,
        )

        attach_files_to_message(msg, attachment_files)
        logger.info("Will generate certificate: %s", str(is_generate_certificate))

        if is_generate_certificate:
            participant_name = row.get("Name")
            certificate_text = row.get("Certificate Text")
            certificate_path = generate_certificate(
                run_id, participant_name, certificate_text
            )

            with open(certificate_path, "rb") as cert_file:
                attachment = MIMEApplication(cert_file.read())
                attachment.add_header(
                    "Content-Disposition",
                    "attachment",
                    filename=f"{participant_name}_certificate.pdf",
                )
                msg.attach(attachment)

        # Implement a simple backoff delay logic to avoid throttling
        send_email_with_backoff_delay()

        request = {
            "Source": msg["From"],
            "Destinations": [recipient_email] + (cc or []) + (bcc or []),
            "RawMessage": {"Data": msg.as_string()},
        }
        client = ses_client
        if tracking_id:
            if (
                not configuration_set
                or cc
                or bcc
                or not any(
                    part.get_content_type() == "text/html" for part in msg.walk()
                )
            ):
                raise ValueError("Invalid tracked message")
            request.update(
                ConfigurationSetName=configuration_set,
                Tags=[{"Name": "tracking_id", "Value": tracking_id}],
            )
            client = tracked_ses_client

        try:
            response = client.send_raw_email(**request)
            return response["MessageId"], "SUCCESS"
        except ClientError as e:
            logger.error("SES send error (%s)", e.response["Error"]["Code"])
            if (
                tracking_id
                and e.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
                >= 500
            ):
                return None, "PENDING"
        except Exception as e:
            logger.error("SES response unavailable (%s)", type(e).__name__)
            if tracking_id:
                return None, "PENDING"
    except Exception as e:
        logger.error("Failed to prepare email (%s)", type(e).__name__)
    finally:
        if certificate_path:
            try:
                Path(certificate_path).unlink()
            except OSError:
                logger.error("Failed to delete certificate file")

    return None, "FAILED"
