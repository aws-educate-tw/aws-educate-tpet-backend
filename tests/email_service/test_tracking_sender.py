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
        handler.lambda_handler({"Records": [record]}, None)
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
    handler.process_email(message | extra)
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
    with pytest.raises(Exception, match="No matching email"):
        handler.process_email(message)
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
    handler.process_email(message)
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
    handler.process_email(message)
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
    handler.process_email(message)
    writes = handler.email_repository._execute
    writes.assert_called_once()
    assert values(writes.call_args)["status"] == "FAILED"
    assert runs.call_count == 3
    assert (
        "failed_email_count = failed_email_count + 1" in runs.call_args_list[1].args[0]
    )
    assert "expected_email_send_count" in runs.call_args_list[2].args[0]
