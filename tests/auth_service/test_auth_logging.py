"""Auth handlers must not log request or provider payloads."""

import json
import logging
import runpy
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[2] / "src" / "auth_service"


@pytest.fixture
def login(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("ENVIRONMENT", "dev")
    client = Mock()
    monkeypatch.setitem(sys.modules, "boto3", Mock(client=Mock(return_value=client)))
    monkeypatch.setitem(sys.modules, "email_service", Mock())
    event = {
        "httpMethod": "POST",
        "headers": {"origin": "http://localhost:3000"},
        "body": json.dumps({"account": "fixture-user", "password": "fixture-password"}),
    }
    return (
        runpy.run_path(str(ROOT / "login/lambda_function.py"))["lambda_handler"],
        client,
        event,
    )


def test_password_and_provider_response_stay_out_of_logs(login, caplog):
    handler, client, event = login
    client.initiate_auth.return_value = {
        "AuthenticationResult": {"AccessToken": "fixture-access-token"}
    }
    result = handler(event, None)
    assert result["statusCode"] == 200
    assert json.loads(result["body"])["access_token"] == "fixture-access-token"
    assert "fixture-" not in caplog.text


@pytest.mark.parametrize(
    "code",
    [
        "UserNotFoundException",
        "NotAuthorizedException",
        "UserNotConfirmedException",
        "UserLambdaValidationException",
        "InvalidParameterException",
    ],
)
def test_dev_authentication_errors_are_indistinguishable(login, caplog, code):
    handler, client, event = login
    client.initiate_auth.side_effect = ClientError(
        {"Error": {"Code": code, "Message": f"{code} for fixture-user"}}, "InitiateAuth"
    )
    result = handler(event, None)
    assert result == {
        "statusCode": 400,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": event["headers"]["origin"],
            "Access-Control-Allow-Credentials": "true",
        },
        "body": json.dumps({"message": "The username or password is incorrect."}),
    }
    assert "fixture-" not in caplog.text
    assert code not in caplog.text


def test_dev_reset_prompt_uses_fixed_message(login, caplog):
    handler, client, event = login
    client.initiate_auth.side_effect = ClientError(
        {
            "Error": {
                "Code": "PasswordResetRequiredException",
                "Message": "fixture-user",
            }
        },
        "InitiateAuth",
    )
    result = handler(event, None)
    assert result["statusCode"] == 400
    assert json.loads(result["body"]) == {
        "message": "Password reset required for the user"
    }
    assert "fixture-" not in caplog.text


def test_dev_first_login_preserves_challenge(login, caplog):
    handler, client, event = login
    client.initiate_auth.return_value = {
        "ChallengeName": "NEW_PASSWORD_REQUIRED",
        "Session": "fixture-session",
        "ChallengeParameters": {},
    }
    result = handler(event, None)
    assert result["statusCode"] == 200
    assert json.loads(result["body"]) == {
        "message": "New password required",
        "challengeName": "NEW_PASSWORD_REQUIRED",
        "session": "fixture-session",
        "challengeParameters": {},
    }
    assert "multiValueHeaders" not in result
    assert "fixture-" not in caplog.text


def test_dev_mfa_requires_managed_login(login, caplog):
    handler, client, event = login
    client.initiate_auth.return_value = {
        "ChallengeName": "SOFTWARE_TOKEN_MFA",
        "Session": "fixture-session",
    }
    result = handler(event, None)
    assert result["statusCode"] == 400
    assert json.loads(result["body"]) == {
        "message": "Additional verification required. Use Continue with TPET."
    }
    assert "multiValueHeaders" not in result
    assert "fixture-" not in caplog.text


def test_dev_malformed_payload_never_reaches_cognito(login, caplog):
    handler, client, event = login
    event["body"] = json.dumps({"account": "fixture-user"})
    result = handler(event, None)
    assert result["statusCode"] == 400
    client.initiate_auth.assert_not_called()
    assert "fixture-" not in caplog.text


def test_non_dev_error_contract_unchanged(login, monkeypatch, caplog):
    _, client, event = login
    monkeypatch.setenv("ENVIRONMENT", "prod")
    handler = runpy.run_path(str(ROOT / "login/lambda_function.py"))["lambda_handler"]
    client.initiate_auth.side_effect = ClientError(
        {"Error": {"Code": "NotAuthorizedException", "Message": "fixture-error"}},
        "InitiateAuth",
    )
    result = handler(event, None)
    assert result["statusCode"] == 400
    assert json.loads(result["body"]) == {"message": "fixture-error"}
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
