"""TPET email login HTTP API and its asynchronous SES delivery handler."""

import hmac
import json
import os
import re
import secrets
import time

import shared
from botocore.exceptions import ClientError


def response(status, **payload):
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps(payload),
    }


def request_email(email):
    email = email.strip().lower()
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise ValueError
    pk = shared.address_key(email)
    request_id = pk + "." + secrets.token_urlsafe(24)
    accepted = response(202, request_id=request_id)
    now = int(time.time())
    item = shared.lookup(pk)
    recent = [int(t) for t in item.get("send_times", []) if t > now - 3600]
    if (
        len(recent) >= shared.HOURLY_LIMIT
        or recent
        and recent[-1] > now - shared.RESEND_DELAY
    ):
        return accepted

    # Reserve this generation before dispatch. A stale worker cannot overwrite a resend.
    pending = shared.digest("request", request_id)
    reserved = shared.update(
        pk,
        "attribute_not_exists(pk) OR last_sent = :previous",
        "SET pending_id = :pending, last_sent = :now, send_times = :times, expires_at = :expires, #ttl = :ttl "
        "REMOVE request_hash, otp_hash, link_hash, account_name, subject_id, masked_email, #attempts",
        {
            ":previous": item.get("last_sent", 0),
            ":now": now,
            ":times": recent + [now],
            ":expires": now + shared.LIFETIME,
            ":ttl": now + 3600,
            ":pending": pending,
        },
    )
    if reserved:
        # Perform all account-specific lookups after returning the same response for every address.
        shared.client("lambda").invoke(
            FunctionName=os.environ["AWS_LAMBDA_FUNCTION_NAME"],
            InvocationType="Event",
            Payload=json.dumps({"deliver": email, "pending": pending}).encode(),
        )
    return accepted


def deliver(email, pending):
    pk = shared.address_key(email)
    try:
        user = shared.eligible_user(email, pk)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "UserNotFoundException":
            return
        raise
    if not user:
        return
    username, attrs = user
    code = f"{secrets.randbelow(100_000_000):08d}"
    token = pk + "." + secrets.token_urlsafe(32)
    destination = attrs["email"]
    masked = destination[0] + "***@" + destination.split("@")[1]
    claimed = shared.update(
        pk,
        "pending_id = :pending AND expires_at > :now",
        "SET request_hash = :pending, otp_hash = :otp, link_hash = :link, "
        "account_name = :account, subject_id = :sub, masked_email = :mask, #attempts = :zero REMOVE pending_id",
        {
            ":pending": pending,
            ":now": int(time.time()),
            ":otp": shared.digest("otp", pending + code),
            ":link": shared.digest("link", token),
            ":account": username,
            ":sub": attrs["sub"],
            ":mask": masked,
            ":zero": 0,
        },
    )
    if not claimed:
        return
    link = f"{os.environ['LOGIN_ORIGIN']}/login/confirm#token={token}"
    body = (
        f"Enter {code} in the browser where you requested this email, "
        f"or open this link and confirm to sign in on this device:\n\n{link}\n\n"
        "Only the most recent email works. The code and link expire 10 minutes "
        "after the request and can only be used once between them. "
        "Never share either. If you did not request this email, ignore it."
    )
    shared.client("ses").send_email(
        Source=os.environ["SENDER"],
        Destination={"ToAddresses": [destination]},
        Message={
            "Subject": {"Data": "Your TPET sign-in email"},
            "Body": {"Text": {"Data": body}},
        },
    )


def redeem(body, preview):
    pk = shared.parse_proof(body)
    item = shared.lookup(pk)
    if item.get("expires_at", 0) <= int(time.time()) or not shared.allowed(
        item.get("subject_id")
    ):
        raise ValueError
    if preview:
        if not hmac.compare_digest(
            item["link_hash"], shared.digest("link", body["token"])
        ):
            raise ValueError
        return response(200, masked_email=item["masked_email"])

    # No Cognito session is persisted, sent in mail or exposed to the browser.
    cognito = shared.client("cognito-idp")
    username = item["account_name"]
    challenge = cognito.initiate_auth(
        ClientId=os.environ["CLIENT_ID"],
        AuthFlow="CUSTOM_AUTH",
        AuthParameters={"USERNAME": username},
    )
    if challenge["ChallengeName"] != "CUSTOM_CHALLENGE":
        raise ValueError
    result = cognito.respond_to_auth_challenge(
        ClientId=os.environ["CLIENT_ID"],
        ChallengeName="CUSTOM_CHALLENGE",
        Session=challenge["Session"],
        ChallengeResponses={"USERNAME": username, "ANSWER": json.dumps(body)},
    )["AuthenticationResult"]
    return response(
        200, access_token=result["AccessToken"], expires_in=result["ExpiresIn"]
    )


def lambda_handler(event, context):
    if not shared.enabled():
        return response(503, error="Unavailable")
    if "deliver" in event and "requestContext" not in event:
        try:
            deliver(event["deliver"], event["pending"])
        except Exception:
            # Surface Lambda delivery failures without recording addresses or credentials.
            raise RuntimeError("Email delivery failed") from None
        return

    try:
        if event.get("headers", {}).get("origin") != os.environ["LOGIN_ORIGIN"]:
            return response(403, error="Forbidden")
        http = event["requestContext"]["http"]
        if (
            http["method"] != "POST"
            or event.get("isBase64Encoded")
            or len(event["body"]) > 2048
        ):
            raise ValueError
        body = json.loads(event["body"])
        if not isinstance(body, dict) or not all(
            isinstance(v, str) for v in body.values()
        ):
            raise ValueError
        path = event["rawPath"].rsplit("/", 1)[-1]
        if path == "request":
            return request_email(body["email"])
        if path in ("preview", "verify"):
            return redeem(body, preview=path == "preview")
    except (KeyError, TypeError, ValueError, ClientError):
        pass
    except Exception:
        return response(503, error="Unavailable")
    return response(400, error="Invalid or expired request")
