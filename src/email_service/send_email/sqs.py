import json
import re

import boto3

sqs_client = boto3.client("sqs")
FINISH_ACTION = "FINISH_SEND_ATTEMPT"


def enqueue_send_result(
    queue_url: str, tracking_id: str, message_id: str | None
) -> None:
    """Defer only the idempotent DB write. Never queue the actual email again."""
    sqs_client.send_message(
        QueueUrl=queue_url,
        DelaySeconds=30,
        MessageBody=json.dumps(
            {
                "action": FINISH_ACTION,
                "tracking_id": tracking_id,
                "ses_message_id": message_id,
            }
        ),
    )


def parse_send_result(body: dict) -> tuple[str, str | None]:
    """A null SES ID is an explicit failure. A missing key is an invalid record."""
    if (
        set(body) != {"action", "tracking_id", "ses_message_id"}
        or body["action"] != FINISH_ACTION
        or not re.fullmatch("[0-9a-f]{32}", body["tracking_id"])
        or (
            body["ses_message_id"] is not None
            and not re.fullmatch("[A-Za-z0-9-]{1,255}", body["ses_message_id"])
        )
    ):
        raise ValueError("Invalid tracked send result")
    return body["tracking_id"], body["ses_message_id"]
