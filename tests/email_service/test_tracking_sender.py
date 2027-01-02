"""Synthetic SES sends. The tests use neither AWS credentials nor recipients."""

import importlib
import json
import re
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from botocore.exceptions import ClientError

SOURCE = Path(__file__).resolve().parents[2] / "src/email_service/send_email"
ADDRESS = "attendee@example.invalid"


@pytest.fixture
def message():
    return {
        "email_id": "one-email",
        "run_id": "run",
        "subject": "Invitation",
        "display_name": "Events",
        "sender_local_part": "events",
        "reply_to": "events@example.invalid",
        "recipient_email": ADDRESS,
        "row_data": {"Email": ADDRESS, "Name": "SyntheticParticipant"},
    }


@pytest.fixture
def sender(monkeypatch):
    for key in (
        "DATABASE_NAME",
        "RDS_CLUSTER_ARN",
        "RDS_CLUSTER_MASTER_USER_SECRET_ARN",
    ):
        monkeypatch.setenv(key, "unused")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("SES_TRACKING_CONFIGURATION_SET", "test-opens")
    monkeypatch.setenv("OPEN_TRACKING_RETENTION_DAYS", "90")
    monkeypatch.setenv("SEND_EMAIL_SQS_QUEUE_URL", "unused")
    monkeypatch.syspath_prepend(str(SOURCE))

    # Each Lambda has independent local modules, including lambda_function.py.
    with (
        patch.dict(sys.modules),
        patch("boto3.client", side_effect=lambda *a, **kw: Mock()),
    ):
        for name in SOURCE.glob("*.py"):
            sys.modules.pop(name.stem, None)
        sys.modules["certificate_generator"] = Mock()
        sys.modules["s3"] = Mock()
        handler = importlib.import_module("lambda_function")
        ses = importlib.import_module("ses")
        ses.send_email_with_backoff_delay = Mock()
        ses.tracked_ses_client.send_raw_email.return_value = {"MessageId": "ses-id"}
        ses.ses_client.send_raw_email.return_value = {"MessageId": "ses-untracked"}
        handler.read_html_template_file_from_s3.return_value = "<p>Hi {{Name}}</p>"
        handler.run_repository._execute = Mock(
            return_value=[
                {
                    "template_file": {"s3_object_key": "template"},
                    "attachment_files": [],
                    "run_type": "EMAIL",
                    "track_opens": True,
                }
            ]
        )
        handler.email_repository._execute = Mock(
            return_value=[{"tracking_id": "saved"}]
        )
        yield handler, ses


def values(call):
    return {
        param["name"]: next(iter(param["value"].values())) for param in call.args[1]
    }


@pytest.mark.parametrize("run_type", ["EMAIL", "RSVP"])
def test_unique_attempt_before_each_send(sender, message, run_type, caplog):
    handler, ses = sender
    runs = handler.run_repository._execute
    runs.return_value[0]["run_type"] = run_type
    writes = handler.email_repository._execute
    ids = []

    def send(**request):
        insert = writes.call_args
        assert "INSERT INTO email_send_attempts" in insert.args[0]
        assert "expires_at" in insert.args[0]
        assert "run_id = :run_id" in insert.args[0]
        tracking_id = values(insert)["tracking_id"]
        assert re.fullmatch("[a-f0-9]{32}", tracking_id)
        assert values(insert) == {
            "tracking_id": tracking_id,
            "email_id": message["email_id"],
            "run_id": message["run_id"],
            "days": 90,
        }
        assert request["ConfigurationSetName"] == "test-opens"
        assert request["Tags"] == [{"Name": "tracking_id", "Value": tracking_id}]
        assert request["Destinations"] == [ADDRESS]
        assert "text/html" in request["RawMessage"]["Data"]
        ids.append(tracking_id)
        return {"MessageId": f"ses-{len(ids)}"}

    ses.tracked_ses_client.send_raw_email.side_effect = send
    record = {"body": json.dumps(message), "receiptHandle": "private-receipt"}
    for n in (1, 2):
        record["messageId"] = f"intent-{n}"
        assert handler.lambda_handler({"Records": [record]}, None) == {
            "batchItemFailures": []
        }
        assert writes.call_count == 2 * n
        finish = writes.call_args
        assert "state = 'PENDING'" in finish.args[0]
        assert values(finish) == {
            "tracking_id": ids[-1],
            "state": "ACCEPTED",
            "message_id": f"ses-{n}",
        }
        assert "e.status IN ('PENDING', 'SCHEDULED')" in finish.args[0]
        assert "UPDATE runs" in finish.args[0]
        assert runs.call_count == n  # Only the lookup; the CTE handles counters.
    assert "track_opens" in runs.call_args_list[0].args[0]
    assert len(set(ids)) == 2
    assert ADDRESS not in caplog.text
    assert "SyntheticParticipant" not in caplog.text
    assert "private-receipt" not in caplog.text
    assert all(i not in caplog.text for i in ids)


@pytest.mark.parametrize(
    ("run", "extra", "config", "days"),
    [
        ({"track_opens": False}, {"track_opens": True}, "test", "90"),
        ({"track_opens": "true"}, {}, "test", "90"),
        ({"run_type": "WEBHOOK"}, {}, "test", "90"),
        ({"run_type": "LOGIN"}, {}, "test", "90"),
        ({}, {"cc": ["copy@example.invalid"]}, "test", "90"),
        ({}, {"bcc": '["hidden@example.invalid"]'}, "test", "90"),
        ({}, {"row_data": {"Email": "another@example.invalid"}}, "test", "90"),
        ({}, {}, "", "90"),
        ({}, {}, "test", "60"),
        ({}, {}, "test", ""),
    ],
)
def test_no_tracking_without_eligibility(
    sender, message, monkeypatch, run, extra, config, days
):
    handler, ses = sender
    monkeypatch.setenv("SES_TRACKING_CONFIGURATION_SET", config)
    monkeypatch.setenv("OPEN_TRACKING_RETENTION_DAYS", days)
    handler.run_repository._execute.return_value[0].update(run)
    handler.process_email(message | extra, "intent")
    ses.tracked_ses_client.send_raw_email.assert_not_called()
    ses.ses_client.send_raw_email.assert_called_once()
    request = ses.ses_client.send_raw_email.call_args.kwargs
    assert "ConfigurationSetName" not in request
    assert "Tags" not in request
    writes = handler.email_repository._execute
    assert writes.call_count == 1
    assert values(writes.call_args)["status"] == "SUCCESS"


def test_no_send_without_durable_attempt(sender, message):
    handler, ses = sender
    handler.email_repository._execute.return_value = []
    handler.process_email(message, "intent")
    assert (
        "ON CONFLICT (tracking_id) DO NOTHING"
        in handler.email_repository._execute.call_args.args[0]
    )
    ses.tracked_ses_client.send_raw_email.assert_not_called()
    ses.ses_client.send_raw_email.assert_not_called()


@pytest.mark.parametrize("http_status", [400, 500, None])
def test_rejection_and_unknown_response(sender, message, caplog, http_status):
    handler, ses = sender
    send = ses.tracked_ses_client.send_raw_email
    send.side_effect = (
        ClientError(
            {
                "Error": {"Code": "MessageRejected", "Message": ADDRESS},
                "ResponseMetadata": {"HTTPStatusCode": http_status},
            },
            "SendRawEmail",
        )
        if http_status
        else TimeoutError(ADDRESS)
    )
    handler.process_email(message, "intent")
    send.assert_called_once()
    assert ADDRESS not in caplog.text
    writes = handler.email_repository._execute.call_args_list
    if http_status == 400:
        assert values(writes[1])["state"] == "FAILED"
        assert len(writes) == 2
        assert handler.run_repository._execute.call_count == 1
    else:
        # The original PENDING attempt can be resolved by a later receipt.
        assert len(writes) == 1
        assert handler.run_repository._execute.call_count == 1


def test_database_error_after_acceptance_does_not_reject_or_resend(
    sender, message, caplog
):
    handler, ses = sender
    writes = handler.email_repository._execute
    writes.side_effect = [[{"tracking_id": "saved"}], RuntimeError(ADDRESS)]
    handler.process_email(message, "intent")
    ses.tracked_ses_client.send_raw_email.assert_called_once()
    assert values(writes.call_args_list[1])["state"] == "ACCEPTED"
    assert writes.call_count == 2
    assert handler.run_repository._execute.call_count == 1
    assert ADDRESS not in caplog.text


def test_untracked_rejection_keeps_existing_failure_count(sender, message):
    handler, ses = sender
    runs = handler.run_repository._execute
    runs.return_value[0]["track_opens"] = False
    ses.ses_client.send_raw_email.side_effect = ClientError(
        {"Error": {"Code": "MessageRejected"}}, "SendRawEmail"
    )
    handler.process_email(message, "intent")
    writes = handler.email_repository._execute
    writes.assert_called_once()
    assert values(writes.call_args)["status"] == "FAILED"
    assert runs.call_count == 3
    assert (
        "failed_email_count = failed_email_count + 1" in runs.call_args_list[1].args[0]
    )
    assert "expected_email_send_count" in runs.call_args_list[2].args[0]


def queue_record(body, message_id="intent"):
    return {"body": json.dumps(body), "messageId": message_id}


@pytest.mark.parametrize("rejected", [False, True])
def test_result_retry_cannot_send_mail_or_increment_twice(
    sender, message, rejected, caplog
):
    handler, ses = sender
    queue = importlib.import_module("sqs").sqs_client
    send = ses.tracked_ses_client.send_raw_email
    if rejected:
        send.side_effect = ClientError(
            {
                "Error": {"Code": "MessageRejected", "Message": ADDRESS},
                "ResponseMetadata": {"HTTPStatusCode": 400},
            },
            "SendRawEmail",
        )
    writes = handler.email_repository._execute
    writes.side_effect = [
        [{"tracking_id": "saved"}],
        RuntimeError(ADDRESS),
        RuntimeError(ADDRESS),
        None,
        None,
    ]
    assert handler.lambda_handler({"Records": [queue_record(message)]}, None) == {
        "batchItemFailures": []
    }
    enqueue = queue.send_message.call_args.kwargs
    payload = json.loads(enqueue["MessageBody"])
    key = values(writes.call_args_list[0])["tracking_id"]
    assert payload == {
        "action": "FINISH_SEND_ATTEMPT",
        "tracking_id": key,
        "ses_message_id": None if rejected else "ses-id",
    }
    assert enqueue["QueueUrl"] == "unused" and enqueue["DelaySeconds"] > 0

    retry = queue_record(payload, "retry")
    # A failed DB-only retry is reported to SQS. A success in the same batch
    # and any duplicate of a successful write must remain safe.
    assert handler.lambda_handler(
        {"Records": [retry, queue_record(payload, "duplicate")]}, None
    ) == {"batchItemFailures": [{"itemIdentifier": "retry"}]}
    assert handler.lambda_handler({"Records": [retry]}, None) == {
        "batchItemFailures": []
    }

    writes_after_reservation = writes.call_args_list[1:]
    assert len(writes_after_reservation) == 4
    assert all(c == writes_after_reservation[0] for c in writes_after_reservation)
    assert values(writes_after_reservation[0])["state"] == (
        "FAILED" if rejected else "ACCEPTED"
    )
    queue.send_message.assert_called_once()
    queue.delete_message.assert_not_called()
    send.assert_called_once()
    ses.ses_client.send_raw_email.assert_not_called()
    handler.run_repository._execute.assert_called_once()
    assert ADDRESS not in caplog.text and key not in caplog.text


def test_original_replay_never_resends_after_db_and_queue_outage(
    sender, message, monkeypatch
):
    handler, ses = sender
    queue = importlib.import_module("sqs").sqs_client
    queue.send_message.side_effect = TimeoutError()
    writes = handler.email_repository._execute
    writes.side_effect = [[{"tracking_id": "saved"}], TimeoutError(), TimeoutError()]
    original = {"Records": [queue_record(message)]}
    pending = {"batchItemFailures": [{"itemIdentifier": "intent"}]}
    assert handler.lambda_handler(original, None) == pending
    assert writes.call_args_list[-1] == writes.call_args_list[-2]
    attempts = handler.run_repository._execute
    expected_key = values(writes.call_args_list[0])["tracking_id"]

    # A pause between the first delivery and retry cannot bypass the reservation.
    monkeypatch.setenv("SES_TRACKING_CONFIGURATION_SET", "")
    attempts.return_value[0]["prior_attempt"] = "PENDING"
    assert handler.lambda_handler(original, None) == pending
    for state in ("ACCEPTED", "FAILED"):
        attempts.return_value[0]["prior_attempt"] = state
        assert handler.lambda_handler(original, None) == {"batchItemFailures": []}
    assert all(
        values(c)["tracking_id"] == expected_key for c in attempts.call_args_list
    )
    ses.tracked_ses_client.send_raw_email.assert_called_once()
    ses.ses_client.send_raw_email.assert_not_called()


def test_invalid_result_is_never_interpreted_as_rejection_or_send(sender, message):
    handler, ses = sender
    body = {"action": "FINISH_SEND_ATTEMPT", "tracking_id": "a" * 32}
    bad = [
        body,
        body | {"ses_message_id": ""},
        body | {"ses_message_id": None, "tracking_id": "bogus"},
        body | {"ses_message_id": None} | message,
        body | {"ses_message_id": None, "action": "UNKNOWN"},
    ]
    records = [queue_record(item, str(i)) for i, item in enumerate(bad)]
    assert handler.lambda_handler({"Records": records}, None) == {
        "batchItemFailures": [{"itemIdentifier": str(i)} for i in range(len(bad))]
    }
    handler.email_repository._execute.assert_not_called()
    handler.run_repository._execute.assert_not_called()
    ses.tracked_ses_client.send_raw_email.assert_not_called()
    ses.ses_client.send_raw_email.assert_not_called()


@pytest.mark.parametrize(
    ("run", "extra", "config"),
    [
        ({"tracking_mailbox": None}, {}, "test"),
        ({"tracking_mailbox": "other@example.invalid"}, {}, "test"),
        ({"run_type": "RSVP"}, {}, "test"),
        ({}, {"cc": ["copy@example.invalid"]}, "test"),
        ({}, {"bcc": ["copy@example.invalid"]}, "test"),
        ({}, {"row_data": {"Email": "other@example.invalid"}}, "test"),
        ({}, {"recipient_email": "other@example.invalid"}, "test"),
        ({}, {}, ""),
    ],
)
def test_preview_tracking_fails_closed(
    sender, message, monkeypatch, run, extra, config
):
    handler, ses = sender
    monkeypatch.setattr(handler, "ENVIRONMENT", "preview")
    monkeypatch.setenv("SES_TRACKING_CONFIGURATION_SET", config)
    runs = handler.run_repository._execute
    runs.return_value[0].update({"tracking_mailbox": ADDRESS} | run)
    handler.process_email(message | extra, "intent")
    ses.tracked_ses_client.send_raw_email.assert_not_called()
    ses.ses_client.send_raw_email.assert_not_called()
    writes = handler.email_repository._execute
    writes.assert_called_once()
    assert values(writes.call_args)["status"] == "FAILED"
    assert (
        "failed_email_count = failed_email_count + 1" in runs.call_args_list[1].args[0]
    )


def test_preview_tracking_only_to_signed_in_mailbox(sender, message, monkeypatch):
    handler, ses = sender
    monkeypatch.setattr(handler, "ENVIRONMENT", "preview")
    runs = handler.run_repository._execute
    runs.return_value[0].update({"tracking_mailbox": ADDRESS.upper()})
    message["row_data"]["Email"] = ADDRESS.capitalize()
    handler.process_email(message, "intent")
    ses.tracked_ses_client.send_raw_email.assert_called_once()
    ses.ses_client.send_raw_email.assert_not_called()


@pytest.mark.parametrize("tracked", [True, False])
def test_rendered_tracking_notice(sender, tracked):
    from email import message_from_string

    _, ses = sender
    template = '<HTML><BODY class="invitation">Hello</BODY></HTML>'
    kwargs = {"tracking_id": "a" * 32, "configuration_set": "test"} if tracked else {}
    ses.send_email(
        "Test", template, {"Email": ADDRESS}, "Team", ADDRESS, "team", **kwargs
    )
    client = ses.tracked_ses_client if tracked else ses.ses_client
    data = client.send_raw_email.call_args.kwargs["RawMessage"]["Data"]
    html = next(
        p
        for p in message_from_string(data).walk()
        if p.get_content_type() == "text/html"
    )
    content = html.get_payload(decode=True).decode()
    if tracked:
        assert (
            content.index("<BODY") < content.index("90 days") < content.index("Hello")
        )
        assert "tracking image" in content
        assert "tracking image" in ses.add_tracking_notice("<p>Test</p>", 90)
    else:
        assert content == template
