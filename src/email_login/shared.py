"""Shared rules for TPET email sign-in. Never log requests or challenges."""

import hashlib
import hmac
import os
import re
from functools import cache

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

# Cognito gives synchronous custom auth triggers five seconds, including SDK I/O.
SDK = Config(connect_timeout=0.5, read_timeout=1, retries={"total_max_attempts": 1})
MAX_ATTEMPTS = 5
LIFETIME = 600
RESEND_DELAY = 60
HOURLY_LIMIT = 5


@cache
def client(service):
    if service == "ses":
        return boto3.client(
            "ses",
            region_name=os.getenv("SES_REGION"),
            config=Config(
                connect_timeout=2, read_timeout=8, retries={"total_max_attempts": 1}
            ),
        )
    # InitiateAuth and RespondToAuthChallenge wait for Cognito to invoke the triggers.
    config = (
        SDK.merge(Config(read_timeout=12))
        if service == "cognito-idp" and os.getenv("SENDER")
        else SDK
    )
    return boto3.client(service, config=config)


@cache
def table():
    return boto3.resource("dynamodb", config=SDK).Table(os.environ["TABLE_NAME"])


@cache
def secret():
    parameter = client("ssm").get_parameter(
        Name=os.environ["KEY_PARAMETER"], WithDecryption=True
    )["Parameter"]
    value = parameter["Value"].encode()
    if parameter["Type"] != "SecureString" or len(value) < 32:
        raise RuntimeError("Invalid email sign-in configuration")
    return value


def digest(kind, value):
    return hmac.new(secret(), f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()


def enabled():
    return os.getenv("EMAIL_LOGIN_ENABLED") == "true" and bool(
        os.getenv("SERVICE_ACCOUNTS", "").strip()
    )


def address_key(email):
    return digest("address", email.strip().lower())


def eligible_user(username, pk):
    user = client("cognito-idp").admin_get_user(
        UserPoolId=os.environ["POOL_ID"], Username=username
    )
    attrs = {a["Name"]: a["Value"] for a in user["UserAttributes"]}
    # Resolve aliases before comparing the canonical Cognito username.
    account = user.get("Username")
    if (
        enabled()
        and account
        and account.casefold()
        not in os.environ["SERVICE_ACCOUNTS"].casefold().split(",")
        and user.get("Enabled") is True
        and user.get("UserStatus") == "CONFIRMED"
        and attrs.get("email_verified") == "true"
        and attrs.get("sub")
        and attrs.get("email")
        and not user.get("UserMFASettingList")
        and not user.get("PreferredMfaSetting")
        and not user.get("MFAOptions")
        and address_key(attrs["email"]) == pk
    ):
        return account, attrs


def parse_proof(body):
    """Only the opaque address lookup key and a random secret travel together."""
    if set(body) == {"token"}:
        value = body["token"]
        length = 43
    elif set(body) == {"request_id", "code"} and re.fullmatch(
        r"[0-9]{8}", body["code"]
    ):
        value = body["request_id"]
        length = 32
    else:
        raise ValueError
    if not re.fullmatch(rf"[a-f0-9]{{64}}\.[A-Za-z0-9_-]{{{length}}}", value):
        raise ValueError
    return value.split(".", 1)[0]


def lookup(pk):
    return table().get_item(Key={"pk": pk}, ConsistentRead=True).get("Item", {})


def update(pk, condition, changes, values):
    """A stale generation, duplicate send, or losing concurrent claim is a normal rejection."""
    aliases = {
        name: name[1:] for name in re.findall(r"#\w+", condition + " " + changes)
    }
    try:
        result = table().update_item(
            Key={"pk": pk},
            ConditionExpression=condition,
            UpdateExpression=changes,
            ExpressionAttributeValues=values,
            ReturnValues="ALL_NEW",
            **({"ExpressionAttributeNames": aliases} if aliases else {}),
        )
        return result["Attributes"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return None
