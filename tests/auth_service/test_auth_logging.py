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
def limiter(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT.parent))
    guard = Mock(return_value=None)
    monkeypatch.setattr("login_rate_limit.guard", guard)
    return guard


@pytest.fixture
def login(monkeypatch, caplog, limiter):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("ENVIRONMENT", "dev")
    client = Mock()
    monkeypatch.setitem(sys.modules, "boto3", Mock(client=Mock(return_value=client)))
    monkeypatch.setitem(sys.modules, "email_service", Mock())
    event = {
        "httpMethod": "POST",
        "headers": {"origin": "http://localhost:3000"},
        "requestContext": {"identity": {"sourceIp": "192.0.2.1"}},
        "body": json.dumps({"account": "fixture-user", "password": "fixture-password"}),
    }
    return (
        runpy.run_path(str(ROOT / "login/lambda_function.py"))["lambda_handler"],
        client,
        event,
    )


def test_password_and_provider_response_stay_out_of_logs(login, caplog, limiter):
    handler, client, event = login
    client.initiate_auth.return_value = {
        "AuthenticationResult": {"AccessToken": "fixture-access-token"}
    }
    result = handler(event, None)
    limiter.assert_called_once_with(event, "password")
    assert result["statusCode"] == 200
    assert json.loads(result["body"])["access_token"] == "fixture-access-token"
    assert "fixture-" not in caplog.text


@pytest.mark.parametrize("status", [429, 503])
def test_dev_guard_precedes_validation_and_auth(login, limiter, status):
    handler, client, event = login
    event["body"] = "{"
    limiter.return_value = {
        "statusCode": status,
        "headers": {"Retry-After": "21"},
        "body": "{}",
    }
    result = handler(event, None)
    limiter.assert_called_once_with(event, "password")
    assert result["statusCode"] == status
    assert result["headers"] == {
        "Retry-After": "21",
        "Access-Control-Allow-Origin": event["headers"]["origin"],
        "Access-Control-Allow-Credentials": "true",
    }
    client.initiate_auth.assert_not_called()


def test_dev_web_source_is_checked_but_never_forwarded_to_cognito(login, limiter):
    handler, client, event = login
    event["body"] = json.dumps({**json.loads(event["body"]), "login_source": "receipt"})
    client.initiate_auth.return_value = {
        "AuthenticationResult": {"AccessToken": "fixture-access-token"}
    }
    assert handler(event, None)["statusCode"] == 200
    assert limiter.call_args.args[0]["headers"]["x-tpet-source"] == "receipt"
    assert "receipt" not in str(client.initiate_auth.call_args)


def test_only_direct_service_refresh_skips_limit(login, limiter):
    handler, client, event = login
    event["headers"] = {"Content-Type": "application/json"}
    event["requestContext"] = {"http": {"method": "POST"}}
    client.initiate_auth.return_value = {
        "AuthenticationResult": {"AccessToken": "fixture-access-token"}
    }
    assert handler(event, None)["statusCode"] == 200
    limiter.assert_not_called()
    event["requestContext"]["apiId"] = "gateway"
    limiter.return_value = {"statusCode": 429, "headers": {}, "body": "{}"}
    assert handler(event, None)["statusCode"] == 429
    limiter.assert_called_once_with(event, "password")
    client.initiate_auth.assert_called_once()


def test_prewarm_and_preflight_skip_limit(login, limiter):
    handler, client, event = login
    assert handler({"action": "PREWARM"}, None)["statusCode"] == 200
    assert handler({**event, "httpMethod": "OPTIONS"}, None)["statusCode"] == 200
    limiter.assert_not_called()
    client.initiate_auth.assert_not_called()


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


@pytest.mark.parametrize("environment", ["preview", "prod", "local-dev"])
def test_non_dev_error_contract_unchanged(
    login, monkeypatch, caplog, limiter, environment
):
    _, client, event = login
    monkeypatch.setenv("ENVIRONMENT", environment)
    handler = runpy.run_path(str(ROOT / "login/lambda_function.py"))["lambda_handler"]
    client.initiate_auth.side_effect = ClientError(
        {"Error": {"Code": "NotAuthorizedException", "Message": "fixture-error"}},
        "InitiateAuth",
    )
    result = handler(event, None)
    limiter.assert_not_called()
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
