"""Auth handlers must not log request or provider payloads."""

import json
import logging
import runpy
import sys
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2] / "src" / "auth_service"


def test_password_and_provider_response_stay_out_of_logs(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    client = Mock()
    client.initiate_auth.return_value = {
        "AuthenticationResult": {"AccessToken": "fixture-access-token"}
    }
    monkeypatch.setitem(sys.modules, "boto3", Mock(client=Mock(return_value=client)))
    monkeypatch.setitem(sys.modules, "email_service", Mock())
    login = runpy.run_path(str(ROOT / "login/lambda_function.py"))["lambda_handler"]
    event = {
        "httpMethod": "POST",
        "headers": {"origin": "http://localhost:3000"},
        "body": json.dumps({"account": "fixture-user", "password": "fixture-password"}),
    }
    result = login(event, None)
    assert json.loads(result["body"])["access_token"] == "fixture-access-token"
    assert "fixture-" not in caplog.text


def test_session_check_omits_bearer_header(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setitem(
        sys.modules, "jwt", Mock(decode=Mock(return_value={"sub": "sample"}))
    )
    check = runpy.run_path(str(ROOT / "is_logged_in/lambda_function.py"))[
        "lambda_handler"
    ]
    result = check({"headers": {"authorization": "Bearer fixture-token"}}, None)
    assert result["body"] == "true"
    assert "fixture-token" not in caplog.text
