"""Test AWS boundaries with synthetic requests. No credentials or external calls."""

import importlib
import json
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "src/email_service"
TRACKING = "a" * 32
TOPIC = "test-topic"


@pytest.fixture
def load_handler(monkeypatch):
    for name in (
        "DATABASE_NAME",
        "RDS_CLUSTER_ARN",
        "RDS_CLUSTER_MASTER_USER_SECRET_ARN",
        "AUTO_RESUMER_SQS_QUEUE_URL",
    ):
        monkeypatch.setenv(name, "local")
    monkeypatch.setenv("TRACKING_TOPIC_ARN", TOPIC)

    def load(folder):
        source = SOURCE / folder
        monkeypatch.syspath_prepend(str(source))
        for file in source.glob("*.py"):
            sys.modules.pop(file.stem, None)
        return importlib.import_module("lambda_function")

    # Each Lambda packages separate copies of its local modules.
    names = {
        f.stem
        for folder in ("list_emails", "email_tracking", "validate_input", "list_runs")
        for f in (SOURCE / folder).glob("*.py")
    }
    original = {k: sys.modules[k] for k in names if k in sys.modules}
    try:
        with patch("boto3.client", side_effect=lambda *a, **kw: Mock()):
            yield load
    finally:
        for key in names:
            sys.modules.pop(key, None)
        sys.modules.update(original)


def notification(kind="Open"):
    return {
        "eventType": kind,
        "mail": {
            "messageId": "ses-id",
            "destination": ["person@example.invalid"],
            "tags": {"tracking_id": [TRACKING]},
            "headers": [{"value": "private subject"}],
        },
        kind.lower(): {
            "timestamp": "2027-01-02T16:00:00+08:00",
            "ipAddress": "192.0.2.1",
            "userAgent": "private",
        },
    }


def envelope(notice):
    return {
        "Sns": {
            "TopicArn": TOPIC,
            "MessageId": "12345678-1234-1234-1234-123456789abc",
            "Message": json.dumps(notice),
        }
    }


@pytest.mark.parametrize("kind", ["Open", "Delivery", "Bounce"])
def test_only_allowed_fields_reach_database(load_handler, kind, caplog):
    handler = load_handler("email_tracking")
    handler.lambda_handler({"Records": [envelope(notification(kind))]}, None)
    args = handler.rds.execute_statement.call_args.kwargs
    assert {p["name"]: p["value"]["stringValue"] for p in args["parameters"]} == {
        "event_id": "12345678123412341234123456789abc",
        "tracking_id": TRACKING,
        "event_type": "email." + kind.lower(),
        "occurred_at": "2027-01-02T08:00:00+00:00",
        "ses_message_id": "ses-id",
    }
    for marker in ("example.invalid", "private", "192.0.2.1"):
        assert marker not in str(args) + caplog.text


def test_unrelated_and_invalid_notifications_are_ignored(load_handler, caplog):
    handler = load_handler("email_tracking")
    wrong_topic = envelope(notification())
    wrong_topic["Sns"]["TopicArn"] = "other"
    notices = [notification("Click"), notification(), notification(), notification()]
    notices[1]["mail"]["destination"].append("copy@example.invalid")
    notices[2]["mail"]["tags"]["tracking_id"] = ["private"]
    notices[3]["open"]["timestamp"] = "2027-01-01T10:00:00"
    handler.lambda_handler(
        {"Records": [wrong_topic, envelope({}), *(envelope(n) for n in notices)]}, None
    )
    handler.rds.execute_statement.assert_not_called()
    assert "private" not in caplog.text


def test_db_outage_retries_and_expiry_has_a_separate_command(load_handler):
    handler = load_handler("email_tracking")
    handler.lambda_handler({"action": "EXPIRE"}, None)
    assert handler.rds.execute_statement.call_args.kwargs["sql"] == handler.EXPIRE
    handler.rds.execute_statement.side_effect = RuntimeError("unavailable")
    with pytest.raises(RuntimeError):
        handler.lambda_handler({"Records": [envelope(notification())]}, None)


@pytest.fixture
def history(load_handler):
    handler = load_handler("list_emails")
    handler.ensure_db_ready = Mock()
    repo = handler.EmailRepository()
    repo.tracking_owner = Mock(return_value={"sender_id": "owner"})
    repo.open_summary = Mock(
        return_value={
            "delivered_count": 96,
            "opened_count": 48,
            "unique_open_rate": 0.5,
        }
    )
    repo.count_emails = Mock(return_value=1)
    repo.list_emails = Mock(return_value=[{"open_tracking": [{"status": "NO_SIGNAL"}]}])
    handler.EmailRepository = Mock(return_value=repo)
    handler.AuthService = Mock()
    event = {
        "headers": {"authorization": "Bearer test"},
        "pathParameters": {"run_id": "test"},
        "queryStringParameters": {"limit": "ALL", "sender_id": "owner"},
    }
    return handler, repo, event


@pytest.mark.parametrize("identity,code", [("owner", 200), ("other", 403), (None, 403)])
def test_history_checks_sender_before_query(history, identity, code):
    handler, repo, event = history
    handler.AuthService.return_value.get_me.return_value = {"user_id": identity}
    result = handler.lambda_handler(event, Mock(aws_request_id="test"))
    assert result["statusCode"] == code
    if code == 200:
        assert repo.list_emails.call_args.kwargs["include_tracking"]
        repo.open_summary.assert_called_once_with("test")
        assert (
            json.loads(result["body"])["open_summary"] == repo.open_summary.return_value
        )
    else:
        repo.list_emails.assert_not_called()
        repo.count_emails.assert_not_called()
        repo.open_summary.assert_not_called()


def test_missing_identity_and_legacy_run(history):
    handler, repo, event = history
    event["headers"] = {}
    assert handler.lambda_handler(event, Mock())["statusCode"] == 401
    repo.tracking_owner.return_value = None
    assert handler.lambda_handler(event, Mock())["statusCode"] == 200
    assert not repo.list_emails.call_args.kwargs["include_tracking"]
    repo.open_summary.assert_not_called()


@pytest.mark.parametrize(
    "body",
    [
        {"track_opens": "true"},
        {"track_opens": 1},
        {"track_opens": True, "run_type": "WEBHOOK"},
        {"track_opens": True, "cc": ["copy@example.invalid"]},
        {"track_opens": True, "bcc": ["copy@example.invalid"]},
    ],
)
def test_invalid_tracking_request_never_queued(load_handler, monkeypatch, body):
    handler = load_handler("validate_input")
    monkeypatch.setenv("OPEN_TRACKING_ENABLED", "true")
    handler.current_user_util = Mock()
    handler.send_message_to_queue = Mock()
    response = handler.lambda_handler(
        {"headers": {"authorization": "Bearer test"}, "body": json.dumps(body)}, None
    )
    assert response["statusCode"] == 400
    handler.send_message_to_queue.assert_not_called()


@pytest.mark.parametrize(
    "enabled,opt_in,code",
    [("false", True, 400), ("false", False, 202), ("true", True, 202)],
)
def test_run_preference(load_handler, monkeypatch, enabled, opt_in, code, caplog):
    handler = load_handler("validate_input")
    monkeypatch.setenv("OPEN_TRACKING_ENABLED", enabled)
    handler.current_user_util = Mock()
    handler.current_user_util.get_current_user_info.return_value = {"user_id": "owner"}
    handler.send_message_to_queue = Mock()
    handler.get_file_info = Mock(return_value={"s3_object_key": "template"})
    handler.get_template = Mock(return_value="<p>Invitation</p>")
    body = {
        "recipient_source": "DIRECT",
        "subject": "Private greeting",
        "template_file_id": "test",
        "recipients": [{"email": "person@example.invalid", "template_variables": {}}],
    }
    if opt_in:
        body["track_opens"] = True
    response = handler.lambda_handler(
        {"headers": {"authorization": "Bearer synthetic"}, "body": json.dumps(body)},
        None,
    )
    assert response["statusCode"] == code, response["body"]
    if code == 202:
        assert handler.send_message_to_queue.call_args.args[1]["track_opens"] is opt_in
    else:
        handler.send_message_to_queue.assert_not_called()
    assert (
        "person@example.invalid" not in caplog.text and "synthetic" not in caplog.text
    )


def test_full_history_keeps_last_short_batch(history):
    handler, repo, event = history
    handler.AuthService.return_value.get_me.return_value = {"user_id": "owner"}
    repo.count_emails.return_value = 823

    def fetch(query, *, include_tracking):
        assert include_tracking
        return [
            {"index": i}
            for i in range(query["offset"], query["offset"] + query["limit"])
        ]

    repo.list_emails.side_effect = fetch
    response = handler.lambda_handler(event, Mock(aws_request_id="test"))
    assert [row["index"] for row in json.loads(response["body"])["data"]] == list(
        range(823)
    )


@pytest.mark.parametrize(
    "status, expired, expected",
    [
        ("SUCCESS", True, "EXPIRED"),
        ("PENDING", False, "PENDING"),
        ("FAILED", False, "FAILED"),
        ("SUCCESS", False, "NOT_TRACKED"),
    ],
)
def test_absent_events_do_not_infer_tracking(load_handler, status, expired, expected):
    repo = load_handler("list_emails").EmailRepository()
    repo._execute = Mock(return_value=[{"status": status, "tracking_expired": expired}])
    rows = repo.list_emails(
        {"run_id": "test", "offset": 500, "limit": 323}, include_tracking=True
    )
    assert rows[0]["open_tracking"] == [
        {
            "status": expected,
            "attempted_at": None,
            "first_opened_at": None,
            "last_opened_at": None,
            "open_count": None,
        }
    ]
    sql, params = repo._execute.call_args.args
    assert "AND offset" not in sql
    assert params[-1]["value"]["longValue"] == 500


@pytest.mark.parametrize(
    "mailbox, addresses, code",
    [
        ("self@example.invalid", ["Self@example.invalid"], 202),
        (
            "self@example.invalid",
            ["self@example.invalid", "other@example.invalid"],
            400,
        ),
        ("self@example.invalid", [], 400),
        (None, ["self@example.invalid"], 400),
    ],
)
def test_preview_requires_own_mailbox(
    load_handler, monkeypatch, mailbox, addresses, code
):
    monkeypatch.setenv("ENVIRONMENT", "preview")
    monkeypatch.setenv("OPEN_TRACKING_ENABLED", "true")
    handler = load_handler("validate_input")
    handler.current_user_util = Mock()
    handler.current_user_util.get_current_user_info.return_value = {
        "user_id": "owner",
        "email": mailbox,
    }
    handler.send_message_to_queue = Mock()
    handler.get_file_info = Mock(return_value={"s3_object_key": "file"})
    handler.get_template = Mock(return_value="<p>Test</p>")
    handler.read_sheet_data_from_s3 = Mock(
        return_value=([{"Email": address} for address in addresses], ["Email"])
    )
    body = {
        "recipient_source": "SPREADSHEET",
        "spreadsheet_file_id": "sheet",
        "subject": "Preview",
        "template_file_id": "template",
        "track_opens": True,
    }

    def submit(data):
        response = handler.lambda_handler(
            {"headers": {"authorization": "Bearer example"}, "body": json.dumps(data)},
            None,
        )
        return response["statusCode"]

    assert submit({**body, "recipient_source": "DIRECT"}) == 400
    assert submit({**body, "run_type": "RSVP"}) == 400
    handler.send_message_to_queue.assert_not_called()
    assert submit(body) == code
    assert handler.send_message_to_queue.call_count == int(code == 202)


@pytest.mark.parametrize(
    "delivered, opened, rate", [(0, 0, None), (1, 0, 0), (96, 48, 0.5), (3, 3, 1)]
)
def test_rate(load_handler, delivered, opened, rate):
    repo = load_handler("list_emails").EmailRepository()
    repo._execute = Mock(
        return_value=[{"opened_count": opened, "delivered_count": delivered}]
    )
    assert repo.open_summary("run")["unique_open_rate"] == rate


def test_filters_do_not_restrict_summary(history):
    handler, repo, event = history
    handler.AuthService.return_value.get_me.return_value = {"user_id": "owner"}
    event["queryStringParameters"] = {"limit": "10", "page": "2", "status": "FAILED"}
    response = handler.lambda_handler(event, Mock())
    assert json.loads(response["body"])["open_summary"]["delivered_count"] == 96
    repo.open_summary.assert_called_once_with("test")


@pytest.mark.parametrize("identity", ["owner", None])
def test_run_page_rates_use_verified_owner_and_one_query(load_handler, identity):
    handler = load_handler("list_runs")
    handler.ensure_db_ready = Mock()
    handler.AuthService = Mock()
    handler.AuthService.return_value.get_me.return_value = {"user_id": identity}
    handler.RunRepository = Mock()
    repo = handler.RunRepository.return_value
    repo.list_runs.return_value = [
        {"run_id": key, "sender_id": sender, "track_opens": key != "off"}
        for key, sender in [
            ("half", "owner"),
            ("zero", "owner"),
            ("empty", "owner"),
            ("off", "owner"),
            ("private", "other"),
        ]
    ]
    repo.count_runs.return_value = 5
    repo.open_rates.return_value = {"half": 0.5, "zero": 0}
    response = handler.lambda_handler(
        {
            "headers": {"authorization": "Bearer test"},
            "queryStringParameters": {"sender_id": "other"},
        },
        Mock(),
    )
    rows = json.loads(response["body"])["data"]
    if identity:
        repo.open_rates.assert_called_once_with(["half", "zero", "empty"], "owner")
        assert [r["unique_open_rate"] for r in rows[:3]] == [0.5, 0, None]
        rows = rows[3:]
    else:
        repo.open_rates.assert_not_called()
    assert all("unique_open_rate" not in row for row in rows)
