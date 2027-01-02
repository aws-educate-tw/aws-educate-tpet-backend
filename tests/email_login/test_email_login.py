"""Offline tests of the Lambda contract. No AWS clients or real messages are used."""

import importlib
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError

ORIGIN = "https://dev.example.test"
EMAIL = "tester@example.test"
ATTRS = {"sub": "existing-user", "email": EMAIL, "email_verified": "true"}
NOW = 12345678


@pytest.fixture()
def app(monkeypatch):
    src = Path(__file__).resolve().parents[2] / "src"
    monkeypatch.syspath_prepend(str(src))
    monkeypatch.syspath_prepend(str(src / "email_login"))
    shared = importlib.import_module("shared")
    api = importlib.import_module("api")
    trigger = importlib.import_module("trigger")
    monkeypatch.setattr(api, "login_rate_limit", Mock(guard=Mock(return_value=None)))
    for key, value in {
        "POOL_ID": "pool",
        "CLIENT_ID": "email",
        "LOGIN_ORIGIN": ORIGIN,
        "SENDER": "mail@example.test",
        "AWS_LAMBDA_FUNCTION_NAME": "test-api",
        "EMAIL_LOGIN_ENABLED": "true",
        "SERVICE_ACCOUNTS": "surveycake,postman,other-service",
    }.items():
        monkeypatch.setenv(key, value)
    db, pool, worker, ses = Mock(), Mock(), Mock(), Mock()
    clients = {"cognito-idp": pool, "lambda": worker, "ses": ses}
    monkeypatch.setattr(shared, "client", clients.__getitem__)
    monkeypatch.setattr(shared, "table", lambda: db)
    monkeypatch.setattr(shared, "secret", lambda: b"local-unit-test-only")
    monkeypatch.setattr(
        api,
        "time",
        SimpleNamespace(time=lambda: NOW, monotonic=lambda: 0, sleep=Mock()),
    )
    monkeypatch.setattr(trigger, "time", api.time)
    db.get_item.return_value = {}
    db.update_item.return_value = {"Attributes": {"pk": shared.address_key(EMAIL)}}
    pool.admin_get_user.return_value = {
        "Username": "tester",
        "Enabled": True,
        "UserStatus": "CONFIRMED",
        "UserAttributes": [{"Name": k, "Value": v} for k, v in ATTRS.items()],
    }
    return SimpleNamespace(
        api=api,
        trigger=trigger,
        shared=shared,
        db=db,
        pool=pool,
        ses=ses,
        worker=worker,
    )


@pytest.mark.parametrize(
    "client_id,username,verified,status,registry,allowed",
    [
        ("outline", "human", "true", "CONFIRMED", "robot", True),
        ("outline", "Robot", "true", "CONFIRMED", "robot", False),
        ("outline", "human", "true", "UNCONFIRMED", "robot", False),
        ("outline", "human", "true", "FORCE_CHANGE_PASSWORD", "robot", False),
        ("outline", "human", "false", "CONFIRMED", "robot", False),
        ("outline", "human", "true", "CONFIRMED", "", False),
        ("web", "human", "true", "CONFIRMED", "robot", True),
        ("web", "Robot", "true", "CONFIRMED", "robot", False),
        ("web", "human", "true", "UNCONFIRMED", "robot", False),
        ("web", "human", "false", "CONFIRMED", "robot", False),
        ("web", "human", "true", "CONFIRMED", "", False),
        ("preview", "human", "true", "CONFIRMED", "robot", True),
        ("preview", "Robot", "true", "CONFIRMED", "robot", False),
        ("preview", "human", "true", "UNCONFIRMED", "robot", False),
        ("preview", "human", "false", "CONFIRMED", "robot", False),
        ("preview", "human", "true", "CONFIRMED", "", False),
        ("password", "Robot", "false", "FORCE_CHANGE_PASSWORD", "", True),
        ("email", "human", "true", "CONFIRMED", "", True),
    ],
)
def test_pre_auth_scope(
    app, monkeypatch, client_id, username, verified, status, registry, allowed
):
    monkeypatch.setenv("OUTLINE_CLIENT_ID", "outline")
    monkeypatch.setenv("WEB_CLIENT_ID", "web")
    monkeypatch.setenv("PREVIEW_CLIENT_ID", "preview")
    monkeypatch.setenv("SERVICE_ACCOUNTS", registry)
    monkeypatch.setenv("EMAIL_LOGIN_ENABLED", "false")
    event = {
        "triggerSource": "PreAuthentication_Authentication",
        "userPoolId": "pool",
        "userName": username,
        "callerContext": {"clientId": client_id},
        "request": {
            "userAttributes": {
                "email_verified": verified,
                "cognito:user_status": status,
            }
        },
        "response": {},
    }
    if allowed:
        assert app.trigger.lambda_handler(event, None) is event
    else:
        with pytest.raises(ValueError, match="Sign-in unavailable"):
            app.trigger.lambda_handler(event, None)
    assert not app.pool.mock_calls and not app.db.mock_calls


def test_password_during_pilot_detach(app, monkeypatch):
    monkeypatch.delenv("OUTLINE_CLIENT_ID", raising=False)
    event = {
        "triggerSource": "PreAuthentication_Authentication",
        "callerContext": {"clientId": "password"},
    }
    assert app.trigger.lambda_handler(event, None) is event


def post(app, route, data, origin=ORIGIN):
    return app.api.lambda_handler(
        {
            "rawPath": "/" + route,
            "headers": {"origin": origin},
            "requestContext": {"http": {"method": "POST"}},
            "body": json.dumps(data),
        },
        None,
    )


def test_source_route_uses_configured_origin_without_requiring_email_login(
    app, monkeypatch
):
    monkeypatch.setenv("EMAIL_LOGIN_ENABLED", "false")
    event = {
        "rawPath": "/dev/source",
        "headers": {"origin": ORIGIN},
        "requestContext": {"http": {"method": "GET", "sourceIp": "192.0.2.1"}},
    }
    limiter = app.api.login_rate_limit
    assert app.api.lambda_handler(event, None) is limiter.source_response.return_value
    limiter.source_response.assert_called_once_with(event, ORIGIN)
    limiter.guard.assert_not_called()
    assert not app.db.mock_calls and not app.pool.mock_calls


@pytest.mark.parametrize(
    "route,operation",
    [("request", "request"), ("preview", "verify"), ("verify", "verify")],
)
@pytest.mark.parametrize("status", [429, 503])
def test_direct_posts_are_limited_before_validation(
    app, route, operation, status, capsys
):
    event = {
        "rawPath": "/dev/" + route,
        "requestContext": {"http": {"method": "POST", "sourceIp": "192.0.2.1"}},
    }
    guard = app.api.login_rate_limit.guard
    guard.return_value = {"statusCode": status, "headers": {"Retry-After": "10"}}
    assert app.api.lambda_handler(event, None) is guard.return_value
    guard.assert_called_once_with(event, operation)
    app.api.time.sleep.assert_not_called()
    assert capsys.readouterr().out == ""
    assert (
        not app.db.mock_calls and not app.pool.mock_calls and not app.worker.mock_calls
    )


def challenge(app, source, client_id="email", **request):
    return app.trigger.lambda_handler(
        {
            "userPoolId": "pool",
            "userName": "tester",
            "callerContext": {"clientId": client_id},
            "triggerSource": source + "_Authentication",
            "request": {"userAttributes": ATTRS, **request},
        },
        None,
    )["response"]


def verify(app, proof):
    return challenge(
        app,
        "VerifyAuthChallengeResponse",
        challengeAnswer=json.dumps(proof),
        privateChallengeParameters={"type": "TPET_EMAIL"},
    )["answerCorrect"]


def conflict():
    return ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem"
    )


def issue(app, return_path="/emailService"):
    result = post(app, "request", {"email": EMAIL, "return_path": return_path})
    reservation = app.db.update_item.call_args.kwargs["ExpressionAttributeValues"]
    assert result["statusCode"] == 202
    request_id = json.loads(result["body"])["request_id"]
    job = json.loads(app.worker.invoke.call_args.kwargs["Payload"])
    app.api.lambda_handler(job, None)
    values = app.db.update_item.call_args.kwargs["ExpressionAttributeValues"]
    item = {
        "otp_hash": values[":otp"],
        "link_hash": values[":link"],
        "request_hash": values[":pending"],
        "account_name": values[":account"],
        "subject_id": values[":sub"],
        "masked_email": values[":mask"],
        "expires_at": NOW + 600,
        "return_path": reservation[":path"],
    }
    app.db.get_item.return_value = {"Item": item}
    app.db.update_item.return_value = {"Attributes": item}
    mail = app.ses.send_email.call_args.kwargs["Message"]["Body"]["Text"]["Data"]
    otp = re.search(r"Enter ([0-9]{8}) ", mail)[1]
    token = re.search(r"/login/confirm#token=([\w.-]+)", mail)[1]
    return {"request_id": request_id, "code": otp}, {"token": token}


def test_request_defers_account_checks_and_stores_no_raw_proof(app):
    code, link = issue(app)
    call = app.worker.invoke.call_args.kwargs
    assert call["InvocationType"] == "Event"
    assert set(json.loads(call["Payload"])) == {"deliver", "pending"}
    db_args = str(app.db.update_item.call_args_list)
    assert code["request_id"] not in db_args and link["token"] not in db_args
    assert code["code"] != app.db.get_item.return_value["Item"]["otp_hash"]
    app.db.update_item.side_effect = conflict()
    app.api.lambda_handler(json.loads(call["Payload"]), None)
    app.ses.send_email.assert_called_once()
    # Count the HTTP request once, never the worker or its retry.
    app.api.login_rate_limit.guard.assert_called_once()


@pytest.mark.parametrize(
    ("seconds", "retry_after"),
    [([59], 1), ([300, 240, 180, 120, 60], 3300), ([3599, 240, 180, 120, 15], 45)],
)
def test_rolling_limits_keep_response_uniform(app, seconds, retry_after):
    app.db.get_item.return_value = {"Item": {"send_times": [NOW - s for s in seconds]}}
    result = post(app, "request", {"email": EMAIL})
    assert result["statusCode"] == 202
    assert json.loads(result["body"]) == {"retry_after": retry_after}
    app.db.update_item.assert_not_called()
    app.worker.invoke.assert_not_called()
    app.pool.admin_get_user.assert_not_called()


@pytest.mark.parametrize("state", ["pending_id", "request_hash"])
def test_resume_during_cooldown_does_not_change_expiry_or_reveal_eligibility(
    app, state
):
    request_id = app.shared.address_key(EMAIL) + "." + "A" * 32
    app.db.get_item.return_value = {
        "Item": {
            "send_times": [NOW - 20],
            "expires_at": NOW + 580,
            state: app.shared.digest("request", request_id),
        }
    }
    result = app.api.request_email(EMAIL, previous_request_id=request_id)
    assert result["statusCode"] == 202
    assert json.loads(result["body"]) == {
        "request_id": request_id,
        "expires_in": 580,
        "retry_after": 40,
    }
    app.db.update_item.assert_not_called()
    app.pool.admin_get_user.assert_not_called()
    app.worker.invoke.assert_not_called()


@pytest.mark.parametrize("match", [False, True])
def test_hourly_limit_never_resumes_unmatched_or_expired_requests(app, match):
    request_id = app.shared.address_key(EMAIL) + "." + "A" * 32
    age = 600 if match else 100
    app.db.get_item.return_value = {
        "Item": {
            "send_times": [NOW - s for s in [900, 840, 780, 720, age]],
            "expires_at": NOW - age + 600,
            "request_hash": app.shared.digest(
                "request", request_id if match else "old"
            ),
        }
    }
    result = app.api.request_email(EMAIL, previous_request_id=request_id)
    assert result["statusCode"] == 202
    assert json.loads(result["body"]) == {"retry_after": 2700}
    app.db.update_item.assert_not_called()
    app.worker.invoke.assert_not_called()


@pytest.mark.parametrize("match", [False, True])
def test_losing_reservation_uses_winners_cooldown_only(app, match):
    request_id = app.shared.address_key(EMAIL) + "." + "A" * 32
    app.db.get_item.side_effect = [
        {},
        {
            "Item": {
                "send_times": [NOW - 3],
                "expires_at": NOW + 597,
                "pending_id": app.shared.digest(
                    "request", request_id if match else "winner"
                ),
            }
        },
    ]
    app.db.update_item.side_effect = conflict()
    result = app.api.request_email(EMAIL, previous_request_id=request_id)
    assert result["statusCode"] == 202
    expected = {"retry_after": 57}
    if match:
        expected.update(request_id=request_id, expires_in=597)
    assert json.loads(result["body"]) == expected
    app.db.update_item.assert_called_once()
    app.worker.invoke.assert_not_called()


@pytest.mark.parametrize(
    "override",
    [
        {"Enabled": False},
        {"UserStatus": "FORCE_CHANGE_PASSWORD"},
        {"UserStatus": "UNCONFIRMED"},
        {"UserMFASettingList": ["SOFTWARE_TOKEN_MFA"]},
        {"PreferredMfaSetting": "SOFTWARE_TOKEN_MFA"},
        {"MFAOptions": [{"DeliveryMedium": "SMS"}]},
        {"Username": "SurveyCake"},
        {"Username": "postman"},
        {"Username": "other-service"},
        {"Username": ""},
    ],
)
def test_ineligible_at_send_and_at_verified_redemption(app, override):
    _, link = issue(app)
    app.pool.admin_get_user.return_value.update(override)
    app.db.update_item.reset_mock()
    assert not verify(app, link)
    app.api.deliver(EMAIL, "new")
    app.db.update_item.assert_not_called()
    app.ses.send_email.assert_called_once()


@pytest.mark.parametrize(
    "override",
    [
        {"email_verified": "false"},
        {"email": "new@example.test"},
        {"sub": "replaced-identity"},
    ],
)
def test_latest_identity_must_match(app, override):
    _, link = issue(app)
    attrs = ATTRS | override
    app.pool.admin_get_user.return_value["UserAttributes"] = [
        {"Name": k, "Value": v} for k, v in attrs.items()
    ]
    assert not verify(app, link)


@pytest.mark.parametrize("attribute", ["sub", "email", "email_verified"])
def test_incomplete_identity_never_gets_mail(app, attribute):
    user = app.pool.admin_get_user.return_value
    user["UserAttributes"] = [
        entry for entry in user["UserAttributes"] if entry["Name"] != attribute
    ]
    app.api.deliver(EMAIL, "new")
    app.ses.send_email.assert_not_called()


def test_verified_user_needs_no_individual_enrollment(app):
    user = app.pool.admin_get_user.return_value
    user["Username"] = "another-user"
    user["UserAttributes"][0]["Value"] = "another-subject"
    app.api.deliver(EMAIL, "new")
    app.ses.send_email.assert_called_once()
    values = app.db.update_item.call_args.kwargs["ExpressionAttributeValues"]
    assert values[":sub"] == "another-subject"


def test_confirm_page_preview_cannot_consume_link_or_start_auth(app, capsys):
    _, link = issue(app)
    app.db.update_item.reset_mock()
    result = post(app, "preview", link)
    assert json.loads(result["body"]) == {"masked_email": "t***@example.test"}
    app.db.update_item.assert_not_called()
    app.pool.initiate_auth.assert_not_called()
    assert post(app, "verify", link, origin="https://invalid.test")["statusCode"] == 403
    app.pool.initiate_auth.assert_not_called()
    app.db.get_item.return_value["Item"]["expires_at"] = NOW
    assert post(app, "preview", link)["statusCode"] == 400
    assert not verify(app, link)
    assert capsys.readouterr().out == ""


def test_verification_metric_counts_expired_proof_before_cognito(app, capsys):
    _, link = issue(app)
    app.db.get_item.return_value["Item"]["expires_at"] = NOW
    assert post(app, "dev/verify", link)["statusCode"] == 400
    app.pool.initiate_auth.assert_not_called()
    assert json.loads(capsys.readouterr().out) == {"email_verification_success": 0}


@pytest.mark.parametrize("proof_index", [0, 1])
def test_both_methods_use_same_conditional_consumption_and_reject_losing_claim(
    app, proof_index
):
    proofs = issue(app)
    assert verify(app, proofs[proof_index])
    claim = app.db.update_item.call_args.kwargs
    assert (
        claim["ConditionExpression"]
        == "request_hash = :request AND subject_id = :sub AND expires_at > :now"
    )
    assert all(
        x in claim["UpdateExpression"]
        for x in ["otp_hash", "request_hash", "link_hash"]
    )
    # Another verify may have seen the same unconsumed record but lost the final conditional write.
    app.db.update_item.side_effect = conflict()
    assert not verify(app, proofs[1 - proof_index])


def test_incorrect_code_attempts_reserved_before_compare(app):
    code, _ = issue(app)
    wrong = "00000000" if code["code"] != "00000000" else "11111111"
    assert not verify(app, dict(code, code=wrong))
    attempt = app.db.update_item.call_args.kwargs
    assert "#attempts < :limit" in attempt["ConditionExpression"]
    assert "request_hash = :request" in attempt["ConditionExpression"]
    assert attempt["ExpressionAttributeValues"][":limit"] == 5
    app.db.update_item.side_effect = conflict()
    assert not verify(app, code)


def test_challenge_only_issues_after_one_verified_custom_challenge(app):
    start = challenge(app, "DefineAuthChallenge", session=[])
    assert start["challengeName"] == "CUSTOM_CHALLENGE" and not start["issueTokens"]
    create = challenge(app, "CreateAuthChallenge", challengeName=start["challengeName"])
    completed = {
        "challengeName": start["challengeName"],
        "challengeMetadata": create["challengeMetadata"],
        "challengeResult": True,
    }
    assert challenge(app, "DefineAuthChallenge", session=[completed])["issueTokens"]
    for session in [
        [completed, completed],
        [dict(completed, challengeResult=False)],
        [dict(completed, challengeName="SRP_A")],
    ]:
        assert challenge(app, "DefineAuthChallenge", session=session)[
            "failAuthentication"
        ]
    with pytest.raises(ValueError):
        challenge(app, "DefineAuthChallenge", client_id="original-password-client")


@pytest.mark.parametrize("setting", ["EMAIL_LOGIN_ENABLED", "SERVICE_ACCOUNTS"])
def test_feature_off_or_missing_service_registry(app, monkeypatch, setting):
    monkeypatch.delenv(setting)
    assert post(app, "request", {"email": EMAIL})["statusCode"] == 503
    app.worker.invoke.assert_not_called()
    with pytest.raises(ValueError):
        challenge(app, "DefineAuthChallenge")


def test_verify_starts_custom_auth_only_and_never_returns_challenge_session(app):
    otp, _ = issue(app)
    app.pool.initiate_auth.return_value = {
        "ChallengeName": "CUSTOM_CHALLENGE",
        "Session": "opaque",
    }
    app.pool.respond_to_auth_challenge.return_value = {
        "AuthenticationResult": {"AccessToken": "fixture", "ExpiresIn": 3600}
    }
    result = post(app, "verify", otp)
    app.pool.initiate_auth.assert_called_once_with(
        ClientId="email", AuthFlow="CUSTOM_AUTH", AuthParameters={"USERNAME": "tester"}
    )
    assert app.pool.respond_to_auth_challenge.call_args.kwargs["Session"] == "opaque"
    assert json.loads(result["body"]) == {
        "access_token": "fixture",
        "expires_in": 3600,
        "return_path": "/emailService",
    }
    assert result["headers"]["Cache-Control"] == "no-store"


def test_resend_invalidates_previous_generation_and_ttl_does_not_define_expiration(app):
    app.db.get_item.return_value = {
        "Item": {"last_sent": NOW - 60, "send_times": [NOW - 3600, NOW - 60]}
    }
    result = app.api.request_email(EMAIL, return_path="/emailHistory")
    assert result["statusCode"] == 202 and set(json.loads(result["body"])) == {
        "request_id"
    }
    write = app.db.update_item.call_args.kwargs
    values = write["ExpressionAttributeValues"]
    assert values[":times"] == [NOW - 60, NOW]
    assert values[":expires"] == NOW + 600 < values[":ttl"]
    assert write["ExpressionAttributeNames"]["#ttl"] == "ttl"
    assert "last_sent = :previous" in write["ConditionExpression"]
    assert "return_path = :path" in write["UpdateExpression"]
    assert values[":path"] == "/emailHistory"
    assert "REMOVE request_hash, otp_hash, link_hash" in write["UpdateExpression"]
    app.db.update_item.side_effect = conflict()
    app.api.lambda_handler(
        json.loads(app.worker.invoke.call_args.kwargs["Payload"]), None
    )
    app.ses.send_email.assert_not_called()


def test_unknown_user_response_is_generic_and_checked_only_in_worker(app):
    app.pool.admin_get_user.side_effect = ClientError(
        {"Error": {"Code": "UserNotFoundException"}}, "AdminGetUser"
    )
    result = post(app, "request", {"email": EMAIL})
    assert result["statusCode"] == 202 and set(json.loads(result["body"])) == {
        "request_id"
    }
    app.pool.admin_get_user.assert_not_called()
    app.api.lambda_handler(
        json.loads(app.worker.invoke.call_args.kwargs["Payload"]), None
    )
    app.ses.send_email.assert_not_called()


def test_delivery_failure_has_no_sensitive_context_in_traceback(app, caplog):
    import traceback

    app.ses.send_email.side_effect = ClientError(
        {"Error": {"Code": "MessageRejected", "Message": EMAIL}}, "SendEmail"
    )
    with pytest.raises(RuntimeError, match="Email delivery failed") as exc:
        app.api.lambda_handler({"deliver": EMAIL, "pending": "pending"}, None)
    report = "".join(traceback.format_exception(exc.value))
    assert EMAIL not in caplog.text + report
    assert "MessageRejected" not in report


@pytest.mark.parametrize("wrong_attempts", [0, 5])
def test_otp_through_all_custom_challenges(app, monkeypatch, wrong_attempts, capsys):
    # Use the actual mailed code, including its leading zero, as the API input.
    monkeypatch.setattr(app.api.secrets, "randbelow", lambda _: 1234567)
    otp, link = issue(app, "/emailHistory/run-42")
    assert otp["code"] == "01234567"
    item = app.db.get_item.return_value["Item"]
    item["attempts"] = 0

    def write(**kwargs):
        values = kwargs["ExpressionAttributeValues"]
        if values[":request"] != item.get("request_hash"):
            raise conflict()
        if ":limit" in values:
            if item["attempts"] >= values[":limit"]:
                raise conflict()
            item["attempts"] += values[":one"]
        else:
            for field in kwargs["UpdateExpression"].removeprefix("REMOVE ").split(", "):
                item.pop(field.lstrip("#"))
        return {"Attributes": item.copy()}

    def start(**kwargs):
        assert kwargs["AuthFlow"] == "CUSTOM_AUTH"
        result = challenge(app, "DefineAuthChallenge", session=[])
        return {"ChallengeName": result["challengeName"], "Session": "local"}

    def answer(**kwargs):
        assert kwargs["Session"] == "local"
        name = kwargs["ChallengeName"]
        created = challenge(app, "CreateAuthChallenge", challengeName=name)
        verified = challenge(
            app,
            "VerifyAuthChallengeResponse",
            privateChallengeParameters=created["privateChallengeParameters"],
            challengeAnswer=kwargs["ChallengeResponses"]["ANSWER"],
        )
        step = {
            "challengeName": name,
            "challengeMetadata": created["challengeMetadata"],
            "challengeResult": verified["answerCorrect"],
        }
        decision = challenge(app, "DefineAuthChallenge", session=[step])
        if not decision["issueTokens"]:
            assert decision["failAuthentication"]
            raise ClientError(
                {"Error": {"Code": "NotAuthorizedException"}}, "RespondToAuthChallenge"
            )
        return {"AuthenticationResult": {"AccessToken": "fixture", "ExpiresIn": 3600}}

    app.db.update_item.side_effect = write
    app.pool.initiate_auth.side_effect = start
    app.pool.respond_to_auth_challenge.side_effect = answer
    for _ in range(wrong_attempts):
        assert post(app, "verify", dict(otp, code="00000000"))["statusCode"] == 400
    if wrong_attempts:
        assert post(app, "verify", otp)["statusCode"] == 400
        assert item["attempts"] == 5
        # The OTP limit leaves the independent, high-entropy link usable.
        result = post(app, "verify", link)
    else:
        result = post(app, "verify", otp)
    assert result["statusCode"] == 200
    assert json.loads(result["body"]) == {
        "access_token": "fixture",
        "expires_in": 3600,
        "return_path": "/emailHistory/run-42",
    }
    assert post(app, "verify", otp)["statusCode"] == 400
    assert post(app, "verify", link)["statusCode"] == 400
    # Wrong codes, over-limit OTP, successful OTP or link, and both replay attempts.
    failures = wrong_attempts + 1 if wrong_attempts else 0
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == [
        {"email_verification_success": value} for value in [0] * failures + [1, 0, 0]
    ]


def test_preserve_alias_case_during_lookup_and_normalize_only_address_key(app):
    email = "Tester@Example.test"
    result = post(app, "request", {"email": f" {email} "})
    assert json.loads(result["body"])["request_id"].startswith(
        app.shared.address_key(EMAIL) + "."
    )
    job = json.loads(app.worker.invoke.call_args.kwargs["Payload"])
    app.api.lambda_handler(job, None)
    app.pool.admin_get_user.assert_called_once_with(UserPoolId="pool", Username=email)
    assert app.ses.send_email.call_args.kwargs["Destination"]["ToAddresses"] == [EMAIL]


@pytest.mark.parametrize(
    "path",
    [
        "https://example.test",
        "//example.test",
        r"/emailHistory/a\b",
        "/emailHistory/..",
        "/campaignService?x=1",
        "/webhookRecords/abc#x",
        "/emailHistory/" + "a" * 250,
    ],
)
def test_restrict_return_path_at_request_and_redemption(app, path):
    _, link = issue(app, path)
    item = app.db.get_item.return_value["Item"]
    assert item["return_path"] == "/emailService"
    item["return_path"] = path
    app.pool.initiate_auth.return_value = {
        "ChallengeName": "CUSTOM_CHALLENGE",
        "Session": "fixture",
    }
    app.pool.respond_to_auth_challenge.return_value = {
        "AuthenticationResult": {"AccessToken": "fixture", "ExpiresIn": 3600}
    }
    assert (
        json.loads(post(app, "verify", link)["body"])["return_path"] == "/emailService"
    )


@pytest.mark.parametrize("account", ["eligible", "missing", "mfa", "service"])
@pytest.mark.parametrize("elapsed", [0.01, 1.5, 4.8])
def test_invalid_verification_has_common_response_and_time_floor(app, account, elapsed):
    if account == "eligible":
        otp, _ = issue(app)
        app.pool.initiate_auth.return_value = {
            "ChallengeName": "CUSTOM_CHALLENGE",
            "Session": "fixture",
        }
        app.pool.respond_to_auth_challenge.side_effect = ClientError(
            {"Error": {"Code": "NotAuthorizedException"}}, "RespondToAuthChallenge"
        )
    else:
        if account == "missing":
            app.pool.admin_get_user.side_effect = ClientError(
                {"Error": {"Code": "UserNotFoundException"}}, "AdminGetUser"
            )
        elif account == "mfa":
            app.pool.admin_get_user.return_value["UserMFASettingList"] = [
                "SOFTWARE_TOKEN_MFA"
            ]
        else:
            app.pool.admin_get_user.return_value["Username"] = "SurveyCake"
        otp = json.loads(post(app, "request", {"email": EMAIL})["body"])
        app.api.lambda_handler(
            json.loads(app.worker.invoke.call_args.kwargs["Payload"]), None
        )
        app.ses.send_email.assert_not_called()
    app.api.time.monotonic = Mock(side_effect=[0, elapsed])
    result = post(app, "verify", dict(otp, code="00000000"))
    assert result == app.api.response(400, error="Invalid or expired request")
    app.api.time.sleep.assert_called_once_with(pytest.approx(5.0 - elapsed))


@pytest.mark.parametrize("route", ["request", "preview", "verify"])
def test_unavailable_dependency_does_not_report_a_bad_proof(app, route, capsys):
    _, link = issue(app)
    app.db.get_item.side_effect = ClientError(
        {"Error": {"Code": "ThrottlingException", "Message": EMAIL}}, "GetItem"
    )
    data = {"email": EMAIL} if route == "request" else link
    assert post(app, route, data) == app.api.response(503, error="Unavailable")
    assert capsys.readouterr().out == ""
    if route == "verify":
        app.api.time.sleep.assert_called_once_with(5.0)
    else:
        app.api.time.sleep.assert_not_called()


def test_slow_failures_are_not_delayed_further(app):
    app.api.time.monotonic = Mock(side_effect=[0, 8.0])
    assert post(app, "verify", {})["statusCode"] == 400
    app.api.time.sleep.assert_not_called()
