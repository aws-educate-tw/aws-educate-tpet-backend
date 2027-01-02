"""Run with RUN_TRACKING_POSTGRES=1 and a local postgres:16-alpine image."""

import importlib
import io
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

SERVICE = Path(__file__).resolve().parents[2] / "src/email_service"
DB = SERVICE / "db"
RUN = "a" * 32
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_TRACKING_POSTGRES") != "1",
    reason="requires local PostgreSQL container",
)


def migration_sql():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    revision = runpy.run_path(
        str(next((DB / "migrations/versions").glob("*23c9c45e28b1*")))
    )
    buf = io.StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buf}
    )
    with Operations.context(context):
        revision["downgrade"]()
        revision["upgrade"]()
    return buf.getvalue()


def handler_queries(monkeypatch):
    for key in (
        "DATABASE_NAME",
        "RDS_CLUSTER_ARN",
        "RDS_CLUSTER_MASTER_USER_SECRET_ARN",
    ):
        monkeypatch.setenv(key, "test")
    with patch.dict(sys.modules), patch("boto3.client", return_value=Mock()):
        for folder in ("list_emails", "send_email"):
            monkeypatch.syspath_prepend(str(SERVICE / folder))
            sys.modules.pop("email_repository", None)
            module = importlib.import_module("email_repository")
            repo = module.EmailRepository()
            repo._execute = Mock(return_value=[])
            if folder == "list_emails":
                repo.list_emails({"run_id": RUN, "limit": 100}, include_tracking=True)
                summary = (
                    "SELECT row_to_json(s) FROM ("
                    + module.OPEN_SUMMARY.replace(":run_id", f"'{RUN}'")
                    + ") s;"
                )
                history = (
                    repo._execute.call_args.args[0]
                    .replace(":run_id", f"'{RUN}'")
                    .replace(":limit", "100")
                    .replace(":offset", "0")
                )
            else:
                reserve = module.START_SEND_ATTEMPT
                finished = module.FINISH_SEND_ATTEMPT
        monkeypatch.syspath_prepend(str(SERVICE / "list_runs"))
        sys.modules.pop("run_repository", None)
        runs = importlib.import_module("run_repository").RunRepository()
        runs._execute = Mock(return_value=[])
        runs.open_rates([RUN], "owner")
        page = (
            runs._execute.call_args.args[0]
            .replace(":owner_id", "'owner'")
            .replace(":ids", f"'{json.dumps([RUN])}'")
        )
        consumer = runpy.run_path(str(SERVICE / "email_tracking/lambda_function.py"))
        return (
            page,
            summary,
            history,
            reserve,
            finished,
            consumer["RECORD_EVENT"],
            consumer["EXPIRE"],
        )


def test_tracking_lifecycle(monkeypatch, tmp_path):
    page, summary, history, reserve, finished, record, expire = handler_queries(
        monkeypatch
    )
    events = [(i, "delivery" if i <= 96 else "bounce", 0) for i in range(1, 101)]
    events.extend((i, "open", 1) for i in range(1, 49))
    events.extend((i, "open", 2) for i in range(1, 25))
    # Reuse the handler's SQL with bound psql variables for synthetic data only.
    sql = [
        (DB / "schema/init-schema.sql").read_text(),
        migration_sql(),
        f"""
    INSERT INTO runs (run_id,run_type,status,created_at,created_year,created_year_month,created_year_month_day,
        subject,template_file,template_file_id,track_opens,expected_email_send_count)
    VALUES ('{RUN}','EMAIL','SENDING',now(),'2027','2027-01','2027-01-01','Test','{{}}','t',true,100);
    INSERT INTO emails (email_id,run_id,created_at,recipient_email,subject,template_file_id,updated_at)
    SELECT lpad(to_hex(i),32,'0'),'{RUN}',now(),'same@example.invalid','Test','t',now() FROM generate_series(1,100) i;
    INSERT INTO email_send_attempts(tracking_id,email_id,attempted_at,expires_at)
    SELECT email_id,email_id,now()-interval '1 day',now()+interval '89 days' FROM emails;
    """,
    ]

    def finish(i):
        return (
            finished.replace(":tracking_id", f"'{i:032x}'")
            .replace(":state", "'ACCEPTED'")
            .replace(":message_id", f"'ses-{i}'")
            + ";"
        )

    sql.append(finish(1))
    inputs = []
    for event_id, (attempt, kind, minute) in enumerate(events, 1):
        inputs.append(
            record.replace(":event_id", f"'{event_id:032x}'")
            .replace(":tracking_id", f"'{attempt:032x}'")
            .replace(":ses_message_id", f"'ses-{attempt}'")
            .replace(":event_type", f"'email.{kind}'")
            .replace(":occurred_at", f"'2027-01-01T12:0{minute}:00Z'")
            + ";"
        )
    # An open arriving before delivery is visible but still outside the rate.
    sql.extend([inputs[100], summary])
    sql.extend(reversed(inputs + inputs[-10:]))
    sql.append(summary)
    sql.append(f"""
        SELECT count(*) FROM ({page}) p;
        UPDATE runs SET sender_id='owner';
        SELECT row_to_json(p) FROM ({page}) p;
    """)
    sql.append(finish(2))
    sql.extend(
        [
            "SELECT json_build_array(status,success_email_count,failed_email_count) FROM runs;",
            f"SELECT json_agg(open_tracking) FROM ({history}) h;",
            (DB / "tracking_metrics.sql").read_text().replace(":run_id", f"'{RUN}'"),
            f"""
        UPDATE email_send_attempts SET attempted_at=now()-interval '61 days';
        INSERT INTO email_send_attempts(tracking_id,email_id,expires_at,state)
        VALUES ('{"b" * 32}','{1:032x}',now()+interval '90 days','ACCEPTED');
        SELECT json_agg(open_tracking) FROM ({history}) h;
        UPDATE email_send_attempts SET expires_at=now()-interval '1 day' WHERE tracking_id='{1:032x}';
        SELECT open_tracking FROM ({history}) h WHERE email_id='{1:032x}';
        """,
            expire + ";",
            inputs[0],
            "SELECT json_build_array((SELECT count(*) FROM email_tracking_events), (SELECT count(*) FROM emails WHERE tracking_expired));",
        ]
    )
    # Model an explicit SES rejection followed by a result-only retry.
    # Replaying the original record cannot reserve it again. Replaying the
    # DB write cannot increment the run's failure count twice.
    rejected = "d" * 32
    claim = (
        reserve.replace(":tracking_id", f"'{rejected}'")
        .replace(":days", "90")
        .replace(":email_id", f"'{rejected}'")
        .replace(":run_id", f"'{rejected}'")
    )
    fail = (
        finished.replace(":tracking_id", f"'{rejected}'")
        .replace(":state", "'FAILED'")
        .replace(":message_id", "NULL")
        + ";"
    )
    sql.extend(
        [
            f"""
            INSERT INTO runs (run_id,run_type,status,created_at,created_year,created_year_month,created_year_month_day,
                subject,template_file,template_file_id,track_opens,expected_email_send_count)
            VALUES ('{rejected}','EMAIL','SENDING',now(),'2027','2027-01','2027-01-01','Test','{{}}','t',true,1);
            INSERT INTO emails (email_id,run_id,created_at,recipient_email,subject,template_file_id,updated_at)
            VALUES ('{rejected}','{rejected}',now(),'same@example.invalid','Test','t',now());
            """,
            f"WITH claimed AS ({claim}) SELECT count(*) FROM claimed;",
            f"WITH claimed AS ({claim}) SELECT count(*) FROM claimed;",
            fail,
            fail,
            f"""
            SELECT json_build_array(r.status,success_email_count,failed_email_count,e.status,a.state,a.ses_message_id)
            FROM runs r JOIN emails e USING (run_id) JOIN email_send_attempts a USING (email_id)
            WHERE r.run_id='{rejected}';
            """,
        ]
    )

    # A third open replayed twice, repeated delivery and a subsequent bounce
    # must not inflate the numerator or denominator. Attempt 1 has expired.
    def extra(event_id, kind):
        return (
            record.replace(":event_id", f"'{event_id:032x}'")
            .replace(":tracking_id", f"'{2:032x}'")
            .replace(":ses_message_id", "'ses-2'")
            .replace(":event_type", f"'email.{kind}'")
            .replace(":occurred_at", "'2027-01-01T12:03:00Z'")
            + ";"
        )

    sql.extend(
        [
            extra(900, "open"),
            extra(900, "open"),
            extra(901, "delivery"),
            extra(902, "bounce"),
            f"SELECT open_tracking FROM ({history}) h WHERE email_id='{2:032x}';",
            summary,
        ]
    )
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--user=postgres",
            "-i",
            "postgres:16-alpine",
            "sh",
            "-ec",
            'initdb -D /tmp/db --no-sync >/dev/null && pg_ctl -D /tmp/db -o "-c listen_addresses= -k /tmp" -l /tmp/log -w start >/dev/null && psql -h /tmp -XqAt -v ON_ERROR_STOP=1 postgres',
        ],
        input="\n".join(sql),
        text=True,
        capture_output=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stderr
    output = list(map(json.loads, result.stdout.splitlines()))
    assert output[0] == {"delivered_count": 0, "opened_count": 0}
    assert output[1] == {"delivered_count": 96, "opened_count": 48}
    assert output[-1] == {"delivered_count": 95, "opened_count": 47}
    third = output[-2][0]
    assert third["first_opened_at"] == "2027-01-01T12:01:00+00:00"
    assert third["last_opened_at"] == "2027-01-01T12:03:00+00:00"
    assert third["open_count"] == 3
    assert output[2] == 0
    assert output[3] == {"run_id": RUN, **output[1]}
    output = output[4:-2]
    run, rows, *metrics, ended, expired, remaining = output[:-3]
    assert sum(row[0]["open_count"] for row in rows) == 72
    assert output[-3:] == [1, 0, ["FAILED", 0, 1, "FAILED", "FAILED", None]]
    assert run == ["SENT", 100, 0]
    assert len(rows) == 100
    first = [
        row[0]["first_opened_at"] for row in rows if row[0]["status"] == "DETECTED"
    ]
    assert first == ["2027-01-01T12:01:00+00:00"] * 48
    assert sum(row[0]["status"] == "NO_SIGNAL" for row in rows) == 52
    assert len(metrics) == 172
    assert all(
        set(m) == {"type", "event_id", "occurred_at", "target_id", "recipient_id"}
        for m in metrics
    )
    assert sum(row[0]["status"] == "ENDED" for row in ended) == 52
    assert sum(row[0]["status"] == "DETECTED" for row in ended) == 48
    assert any([a["status"] for a in row] == ["DETECTED", "NO_SIGNAL"] for row in ended)
    assert expired[0] == {
        "status": "EXPIRED",
        "first_opened_at": None,
        "last_opened_at": None,
        "open_count": None,
        "attempted_at": None,
    }
    assert remaining == [169, 1]
    evidence = tmp_path / "metrics.ndjson"
    evidence.write_text("".join(json.dumps(m) + "\n" for m in metrics))
    print(f"Synthetic metrics: {evidence}")
