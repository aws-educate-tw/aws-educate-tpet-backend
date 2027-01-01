"""Run the existing password handlers offline with synthetic sensitive values."""

import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[2]
MARKER = "private-fixture-value"


def test_password_login_omits_payloads_and_errors(monkeypatch, caplog):
    pool = Mock()
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda _: pool))
    monkeypatch.setitem(
        sys.modules, "email_service", SimpleNamespace(EmailService=Mock)
    )
    login = runpy.run_path(str(ROOT / "src/auth_service/login/lambda_function.py"))[
        "lambda_handler"
    ]
    event = {
        "httpMethod": "POST",
        "headers": {"origin": "https://dev.example.test"},
        "body": json.dumps({"account": "fixture", "password": MARKER}),
    }
    pool.initiate_auth.return_value = {"AuthenticationResult": {"AccessToken": MARKER}}
    assert json.loads(login(event, None)["body"])["access_token"] == MARKER
    pool.initiate_auth.return_value = {
        "ChallengeName": "NEW_PASSWORD_REQUIRED",
        "Session": MARKER,
        "ChallengeParameters": {},
    }
    assert json.loads(login(event, None)["body"])["session"] == MARKER
    pool.initiate_auth.side_effect = ClientError(
        {"Error": {"Code": "NotAuthorizedException", "Message": MARKER}}, "InitiateAuth"
    )
    assert login(event, None)["statusCode"] == 400
    assert MARKER not in caplog.text


def test_status_and_authorizer_omit_bearer_and_errors(monkeypatch, caplog):
    token = Mock()
    token.decode.return_value = {"sub": "fixture"}
    monkeypatch.setitem(sys.modules, "jwt", token)
    status = runpy.run_path(
        str(ROOT / "src/auth_service/is_logged_in/lambda_function.py")
    )
    event = {"headers": {"authorization": f"Bearer {MARKER}"}}
    assert status["lambda_handler"](event, None)["body"] == "true"

    monkeypatch.setitem(sys.modules, "jose", SimpleNamespace(jwk=Mock(), jwt=token))
    monkeypatch.setitem(
        sys.modules, "jose.exceptions", SimpleNamespace(JWTError=ValueError)
    )
    monkeypatch.setitem(
        sys.modules,
        "jose.utils",
        SimpleNamespace(base64url_decode=lambda _: b'{"kid":"test"}'),
    )
    requests = Mock()
    requests.get.return_value.json.return_value = {"keys": [{"kid": "test"}]}
    monkeypatch.setitem(sys.modules, "requests", requests)
    authorize = runpy.run_path(
        str(ROOT / "terraform/lambda_authorizer/lambda_authorizer/lambda_function.py")
    )["lambda_handler"]
    assert authorize(event, None) == {"isAuthorized": True}
    token.decode.side_effect = ValueError(MARKER)
    assert authorize(event, None) == {"isAuthorized": False}
    assert MARKER not in caplog.text
