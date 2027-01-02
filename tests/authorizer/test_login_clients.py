"""Exercise the deployed authorizer with a local Cognito-style signing key."""

import importlib.util
import logging
import time
from pathlib import Path

import pytest
import rsa
from jose import jwk, jwt

SOURCE = (
    Path(__file__).resolve().parents[2]
    / "terraform/lambda_authorizer/lambda_authorizer/lambda_function.py"
)


@pytest.fixture(scope="module")
def signing_key():
    public, private = rsa.newkeys(2048)
    key = jwk.construct(public.save_pkcs1(), algorithm="RS256").to_dict()
    return {**key, "kid": "fixture"}, private.save_pkcs1()


@pytest.fixture
def authorize(monkeypatch, signing_key, caplog):
    public, private = signing_key
    monkeypatch.setenv("CURRENT_AWS_REGION", "us-east-1")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "us-east-1_test")
    monkeypatch.setenv("COGNITO_CLIENT_ID", "password")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    caplog.set_level(logging.INFO)
    spec = importlib.util.spec_from_file_location("authorizer", SOURCE)

    def check(*, enabled=True, **claims):
        monkeypatch.setenv("COGNITO_EMAIL_CLIENT_ID", "email" if enabled else "")
        monkeypatch.setenv("COGNITO_SITE_CLIENT_ID", "website" if enabled else "")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.JWKS = {"keys": [public]}
        payload = {
            "iss": module.COGNITO_ISSUER,
            "exp": int(time.time()) + 300,
            "sub": "fixture-user",
            "token_use": "access",
            "client_id": "password",
            **claims,
        }
        token = jwt.encode(
            {k: v for k, v in payload.items() if v is not None},
            private,
            algorithm="RS256",
            headers={"kid": public["kid"]},
        )
        event = {"headers": {"authorization": f"Bearer {token}"}}
        result = module.lambda_handler(event, None)
        assert token not in caplog.text
        return result["isAuthorized"]

    return check


@pytest.mark.parametrize("client", ["password", "email", "website"])
def test_only_approved_clients(authorize, client):
    assert authorize(client_id=client)
    assert authorize(enabled=False, client_id=client) is (client == "password")


@pytest.mark.parametrize(
    "claims",
    [
        {"client_id": "outline"},
        {"client_id": ""},
        {"client_id": None},
        {"token_use": "id", "aud": "password"},
        {"token_use": None},
        {"iss": "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_other"},
        {"iss": None},
        {"sub": None},
        {"exp": None},
        {"exp": int(time.time()) - 60},
    ],
)
def test_rejected_access_tokens(authorize, claims):
    assert not authorize(**claims)


def test_non_dev_keeps_existing_audience_check(monkeypatch, authorize):
    monkeypatch.setenv("ENVIRONMENT", "prod")
    assert authorize(client_id="password")
    assert not authorize(client_id="website", aud="website")
