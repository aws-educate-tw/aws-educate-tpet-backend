"""Accept the three SES events from the dedicated SNS topic. Never log envelopes."""

import json
import os
import re
from datetime import UTC, datetime
from uuid import UUID

import boto3

rds = boto3.client("rds-data")

# A replay cannot change an attempt, and late notifications cannot revive deleted data.
# The SNS notification ID identifies an occurrence. The SES ID identifies a send.
RECORD_EVENT = """
WITH recorded AS (
    INSERT INTO email_tracking_events(event_id, tracking_id, event_type, occurred_at)
    SELECT :event_id, tracking_id, :event_type, CAST(:occurred_at AS timestamptz)
    FROM email_send_attempts
    WHERE tracking_id = :tracking_id AND expires_at > now() AND state <> 'FAILED'
      AND (ses_message_id IS NULL OR ses_message_id = :ses_message_id)
    ON CONFLICT (event_id) DO NOTHING
    RETURNING tracking_id
), confirmed AS (
    UPDATE email_send_attempts SET state = 'ACCEPTED', ses_message_id = :ses_message_id
    WHERE tracking_id IN (SELECT tracking_id FROM recorded) AND state = 'PENDING'
    RETURNING email_id, attempted_at
), accepted AS (
    UPDATE emails e SET status = 'SUCCESS', sent_at = c.attempted_at, updated_at = now()
    FROM confirmed c WHERE e.email_id = c.email_id AND e.status IN ('PENDING', 'SCHEDULED')
    RETURNING e.run_id
)
UPDATE runs SET success_email_count = success_email_count + 1,
    status = CASE WHEN status = 'SENDING'
                  AND success_email_count + failed_email_count + 1 >= expected_email_send_count
             THEN CASE WHEN failed_email_count > 0 THEN 'FAILED' ELSE 'SENT' END
             ELSE status END
WHERE run_id IN (SELECT run_id FROM accepted)
"""

# Delete the association and all its events together. Retain only a marker for history.
EXPIRE = """
WITH expired AS (
    DELETE FROM email_send_attempts WHERE expires_at <= now() RETURNING email_id
)
UPDATE emails SET tracking_expired = TRUE
WHERE email_id IN (SELECT email_id FROM expired)
"""


def execute(sql, **values):
    rds.execute_statement(
        resourceArn=os.environ["RDS_CLUSTER_ARN"],
        secretArn=os.environ["RDS_CLUSTER_MASTER_USER_SECRET_ARN"],
        database=os.environ["DATABASE_NAME"],
        sql=sql,
        parameters=[
            {"name": name, "value": {"stringValue": value}}
            for name, value in values.items()
        ],
    )


def parse_notification(sns):
    if sns["TopicArn"] != os.environ["TRACKING_TOPIC_ARN"]:
        return None
    notice = json.loads(sns["Message"])
    kind = notice["eventType"]
    if kind not in ("Open", "Delivery", "Bounce"):
        return None
    mail = notice["mail"]
    destinations = mail["destination"]
    tags = mail["tags"]["tracking_id"]
    if not isinstance(destinations, list) or len(destinations) != 1:
        return None
    if (
        not isinstance(tags, list)
        or len(tags) != 1
        or not re.fullmatch("[0-9a-f]{32}", tags[0])
    ):
        return None
    occurred_at = datetime.fromisoformat(notice[kind.lower()]["timestamp"])
    if occurred_at.tzinfo is None or not re.fullmatch(
        "[A-Za-z0-9-]{1,255}", mail["messageId"]
    ):
        return None
    return {
        "event_id": UUID(sns["MessageId"]).hex,
        "tracking_id": tags[0],
        "ses_message_id": mail["messageId"],
        "event_type": "email." + kind.lower(),
        "occurred_at": occurred_at.astimezone(UTC).isoformat(),
    }


def lambda_handler(event, context):
    if event == {"action": "EXPIRE"}:
        execute(EXPIRE)
        return
    for record in event["Records"]:
        try:
            values = parse_notification(record["Sns"])
        except (KeyError, TypeError, ValueError, AttributeError):
            # Malformed provider payloads must not leak headers or destinations in errors.
            continue
        if values:
            execute(RECORD_EVENT, **values)
