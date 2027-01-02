"""Per-operation dev limits shared by the password and email HTTP handlers."""

import hashlib
import hmac
import json
import os
import re
import time
from functools import cache
from ipaddress import ip_address, ip_network

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

LIMITS = {"password": 30, "request": 10, "verify": 30}
SDK = Config(connect_timeout=1, read_timeout=2, retries={"total_max_attempts": 1})


@cache
def client(service):
    return boto3.client(service, config=SDK)


@cache
def signing_key():
    key = client("ssm").get_parameter(
        Name=os.environ["LOGIN_RATE_KEY"], WithDecryption=True
    )["Parameter"]
    if key["Type"] != "SecureString" or len(key["Value"]) < 32:
        raise ValueError("Invalid signing key")
    return key["Value"].encode()


def digest(value):
    return hmac.new(signing_key(), value.encode(), hashlib.sha256).hexdigest()


@cache
def cloudfront_origins():
    return [ip_network(c) for c in os.getenv("CLOUDFRONT_ORIGINS", "").split(",") if c]


def source_id(event, now):
    context = event["requestContext"]
    peer = ip_address((context.get("identity") or context["http"])["sourceIp"])
    # Only trust the final CloudFront hop on an AWS origin-facing connection.
    # HTTP APIs can translate X-Forwarded-For into Forwarded.
    if any(peer in network for network in cloudfront_origins()):
        headers = event["headers"]
        chain = headers.get("x-forwarded-for", "").split(",")
        if not chain[0]:
            chain = re.findall(
                r'(?i)(?:^|[,;])\s*for="?\[?([\da-f:.]+)', headers.get("forwarded", "")
            )
        for item in reversed(chain[-2:]):
            try:
                candidate = ip_address(item.strip())
            except ValueError:
                break
            if candidate != peer:
                peer = candidate
                break
    address = getattr(peer, "ipv4_mapped", None) or peer
    return digest(f"ip:{now // 60}:{address}")[:32]


def response(status, **data):
    return {
        "statusCode": status,
        "headers": {"Cache-Control": "no-store", "Content-Type": "application/json"},
        "body": json.dumps(data),
    }


def source_response(event, origin):
    # The browser contacts the gateway directly. No login proof or IP leaves it.
    if event["headers"].get("origin") != origin:
        return response(403, message="Forbidden")
    try:
        now = int(time.time())
        value = f"{now}.{source_id(event, now)}"
        result = response(200, source=value + "." + digest("source:" + value))
        result["headers"]["Access-Control-Allow-Origin"] = origin
        return result
    except (BotoCoreError, ClientError, KeyError, ValueError):
        return response(503, message="Temporarily unavailable.")


def visitor(event, now):
    proof = event["headers"].get("x-tpet-source", "")
    if re.fullmatch(r"[0-9]{10}\.[a-f0-9]{32}\.[a-f0-9]{64}", proof):
        ts, visitor_id, signature = proof.split(".")
        if int(ts) // 60 == now // 60 and hmac.compare_digest(
            digest(f"source:{ts}.{visitor_id}"), signature
        ):
            return visitor_id
    return source_id(event, now)


def guard(event, operation):
    """Count before parsing credentials. TTL only reclaims expired buckets."""
    now = int(time.time())
    minute, elapsed = divmod(now, 60)
    try:
        key = f"{operation}:{minute}:{visitor(event, now)}"
        client("dynamodb").update_item(
            TableName=os.environ["LOGIN_RATE_TABLE"],
            Key={"pk": {"S": key}},
            UpdateExpression="SET #ttl = :expires ADD hits :one",
            ConditionExpression="attribute_not_exists(hits) OR hits < :limit",
            ExpressionAttributeNames={"#ttl": "ttl"},
            ExpressionAttributeValues={
                ":one": {"N": "1"},
                ":limit": {"N": str(LIMITS[operation])},
                ":expires": {"N": str((minute + 2) * 60)},
            },
        )
        return None
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            result = response(429, message="Too many attempts. Please try again later.")
            result["headers"]["Retry-After"] = str(60 - elapsed)
            return result
    except (BotoCoreError, KeyError, ValueError):
        pass
    # Do not send mail or attempt authentication with an unavailable limiter.
    print("Login rate limit unavailable")
    return response(503, message="Sign-in temporarily unavailable.")
