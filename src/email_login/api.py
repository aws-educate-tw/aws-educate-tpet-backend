"""TPET email login HTTP API and its asynchronous SES delivery handler."""

import hmac
import json
import os
import re
import secrets
import time

import shared
from botocore.exceptions import ClientError

import login_rate_limit

# Allow for both Cognito calls and normal trigger startup on failed verification.
VERIFY_FAILURE_FLOOR_SECONDS = 5.0


def response(status, **payload):
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps(payload),
    }


def request_email(email, return_path="/emailService", previous_request_id=""):
    email = email.strip()
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise ValueError
    pk = shared.address_key(email)
    # On a lost reservation, read the winning generation once. Never replace
    # a working browser request with an ID that wasn't stored.
    for read in range(2):
        item = shared.lookup(pk)
        now = int(time.time())
        recent = [int(t) for t in item.get("send_times", []) if t > now - 3600]
        next_send = recent[-1] + shared.RESEND_DELAY if recent else now
        if len(recent) >= shared.HOURLY_LIMIT:
            next_send = max(next_send, recent[-shared.HOURLY_LIMIT] + 3600)
        if read or next_send > now:
            retry_after = max(1, next_send - now)
            remaining = int(item.get("expires_at", 0)) - now
            if previous_request_id and remaining > 0:
                previous = shared.digest("request", previous_request_id)
                if any(
                    hmac.compare_digest(previous, item.get(field, ""))
                    for field in ("pending_id", "request_hash")
                ):
                    return response(
                        202,
                        request_id=previous_request_id,
                        expires_in=remaining,
                        retry_after=retry_after,
                    )
            return response(202, retry_after=retry_after)

        request_id = pk + "." + secrets.token_urlsafe(24)
        pending = shared.digest("request", request_id)
        reserved = shared.update(
            pk,
            "attribute_not_exists(pk) OR last_sent = :previous",
            "SET pending_id = :pending, last_sent = :now, send_times = :times, expires_at = :expires, "
            "return_path = :path, #ttl = :ttl "
            "REMOVE request_hash, otp_hash, link_hash, account_name, subject_id, masked_email, #attempts",
            {
                ":previous": item.get("last_sent", 0),
                ":now": now,
                ":times": recent + [now],
                ":expires": now + shared.LIFETIME,
                ":path": return_path,
                ":ttl": now + 3600,
                ":pending": pending,
            },
        )
        if reserved:
            shared.client("lambda").invoke(
                FunctionName=os.environ["AWS_LAMBDA_FUNCTION_NAME"],
                InvocationType="Event",
                Payload=json.dumps({"deliver": email, "pending": pending}).encode(),
            )
            return response(202, request_id=request_id)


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


def login_return_path(value):
    """Only the protected TPET routes are valid destinations. Drop query data."""
    if (
        isinstance(value, str)
        and len(value) <= 256
        and re.fullmatch(
            r"/(?:emailService|webhookService|(?:emailHistory|campaignService|webhookRecords)(?:/[A-Za-z0-9_-]+)?)",
            value,
        )
    ):
        return value
    return "/emailService"


def redeem(body, preview):
    pk = shared.parse_proof(body)
    item = shared.lookup(pk)
    if item.get("expires_at", 0) <= int(time.time()) or not item.get("subject_id"):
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
    return_path = login_return_path(item.get("return_path"))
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
        200,
        access_token=result["AccessToken"],
        expires_in=result["ExpiresIn"],
        return_path=return_path,
    )


def lambda_handler(event, context):
    method = event.get("requestContext", {}).get("http", {}).get("method")
    path = event.get("rawPath", "").rsplit("/", 1)[-1]
    if method == "GET" and path == "source":
        return login_rate_limit.source_response(event, os.environ["LOGIN_ORIGIN"])

    if not shared.enabled():
        return response(503, error="Unavailable")
    if "deliver" in event and "requestContext" not in event:
        try:
            deliver(event["deliver"], event["pending"])
        except Exception:
            # Surface Lambda delivery failures without recording addresses or credentials.
            raise RuntimeError("Email delivery failed") from None
        return

    if method == "POST" and path in ("request", "preview", "verify"):
        operation = "request" if path == "request" else "verify"
        limited = login_rate_limit.guard(event, operation)
        if limited is not None:
            return limited

    started = time.monotonic()
    result = handle_http(event)
    if path != "verify":
        return result

    status = result["statusCode"]
    if status in (200, 400) and method == "POST":
        # Include rejections before Cognito. Log only a 0/1 sample, never the proof.
        print(json.dumps({"email_verification_success": int(status == 200)}))
    if status >= 400:
        # Pending and ineligible requests skip Cognito. Delay only failures,
        # and subtract work already done so the usual response time is uniform.
        remaining = VERIFY_FAILURE_FLOOR_SECONDS - (time.monotonic() - started)
        if remaining > 0:
            time.sleep(remaining)
    return result


def handle_http(event):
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
            return request_email(
                body["email"],
                login_return_path(body.get("return_path")),
                body.get("previous_request_id", ""),
            )
        if path in ("preview", "verify"):
            return redeem(body, preview=path == "preview")
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in {
            "NotAuthorizedException",
            "UserNotFoundException",
            "UserNotConfirmedException",
            "PasswordResetRequiredException",
        }:
            return response(503, error="Unavailable")
    except (KeyError, TypeError, ValueError):
        pass
    except Exception:
        return response(503, error="Unavailable")
    return response(400, error="Invalid or expired request")
