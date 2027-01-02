"""One Cognito custom challenge for both email proofs, scoped to the email client."""

import hmac
import json
import os
import time

import shared

CHALLENGE = "CUSTOM_CHALLENGE"
MARKER = "TPET_EMAIL"


def verify(request, username):
    if (
        request.get("userNotFound")
        or request.get("privateChallengeParameters", {}).get("type") != MARKER
    ):
        return False
    attrs = request["userAttributes"]
    if not attrs.get("sub") or attrs.get("email_verified") != "true":
        return False
    proof = json.loads(request["challengeAnswer"])
    pk = shared.parse_proof(proof)
    if pk != shared.address_key(attrs["email"]):
        return False

    if "code" in proof:
        # Reserve one attempt atomically before comparing, even for parallel submissions.
        request_hash = shared.digest("request", proof["request_id"])
        item = shared.update(
            pk,
            "request_hash = :request AND subject_id = :sub AND expires_at > :now AND #attempts < :limit",
            "SET #attempts = #attempts + :one",
            {
                ":request": request_hash,
                ":sub": attrs["sub"],
                ":now": int(time.time()),
                ":limit": shared.MAX_ATTEMPTS,
                ":one": 1,
            },
        )
        if not item or not hmac.compare_digest(
            item["otp_hash"], shared.digest("otp", request_hash + proof["code"])
        ):
            return False
    else:
        item = shared.lookup(pk)
        if (
            item.get("subject_id") != attrs["sub"]
            or item.get("expires_at", 0) <= int(time.time())
            or not hmac.compare_digest(
                item.get("link_hash", ""), shared.digest("link", proof["token"])
            )
        ):
            return False

    user = shared.eligible_user(username, pk)
    if not user or user[1]["sub"] != attrs["sub"]:
        return False

    # Both paths consume this same generation. Never authorize a replay, even after a trigger timeout.
    return (
        shared.update(
            pk,
            "request_hash = :request AND subject_id = :sub AND expires_at > :now",
            "REMOVE request_hash, link_hash, otp_hash, subject_id, account_name, masked_email, return_path, #attempts",
            {
                ":request": item["request_hash"],
                ":sub": attrs["sub"],
                ":now": int(time.time()),
            },
        )
        is not None
    )


def check_managed_login(event):
    # This hook is pool-wide. Never put registry lookups or network calls on
    # the existing TPET password and custom-auth paths.
    if event["callerContext"]["clientId"] not in (
        os.getenv("OUTLINE_CLIENT_ID"),
        os.getenv("WEB_CLIENT_ID"),
        os.getenv("PREVIEW_CLIENT_ID"),
    ):
        return event
    if event["request"].get("userNotFound"):
        return event
    attrs = event["request"]["userAttributes"]
    accounts = os.getenv("SERVICE_ACCOUNTS", "").strip()
    if (
        event["userPoolId"] != os.environ["POOL_ID"]
        or not accounts
        or event["userName"].casefold() in accounts.casefold().split(",")
        or attrs.get("email_verified") != "true"
        or attrs.get("cognito:user_status") != "CONFIRMED"
    ):
        raise ValueError("Sign-in unavailable")
    return event


def lambda_handler(event, context):
    if event.get("triggerSource") == "PreAuthentication_Authentication":
        return check_managed_login(event)

    if (
        not shared.enabled()
        or event.get("userPoolId") != os.environ["POOL_ID"]
        or event.get("callerContext", {}).get("clientId") != os.environ["CLIENT_ID"]
    ):
        raise ValueError("Email login unavailable")

    source = event["triggerSource"]
    request = event["request"]
    session = request.get("session", [])
    if source == "DefineAuthChallenge_Authentication":
        if not session:
            event["response"] = {
                "issueTokens": False,
                "failAuthentication": False,
                "challengeName": CHALLENGE,
            }
        else:
            passed = (
                len(session) == 1
                and session[0].get("challengeName") == CHALLENGE
                and session[0].get("challengeMetadata") == MARKER
                and session[0].get("challengeResult") is True
                and not request.get("userNotFound")
            )
            event["response"] = {
                "issueTokens": passed,
                "failAuthentication": not passed,
            }
    elif (
        source == "CreateAuthChallenge_Authentication"
        and request["challengeName"] == CHALLENGE
        and not session
    ):
        event["response"] = {
            "privateChallengeParameters": {"type": MARKER},
            "publicChallengeParameters": {},
            "challengeMetadata": MARKER,
        }
    elif source == "VerifyAuthChallengeResponse_Authentication":
        try:
            correct = verify(request, event["userName"])
        except (KeyError, TypeError, ValueError):
            correct = False
        except Exception:
            raise RuntimeError("Email verification unavailable") from None
        event["response"] = {"answerCorrect": correct}
    else:
        raise ValueError("Invalid challenge")
    return event
