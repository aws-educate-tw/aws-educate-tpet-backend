"""Offline contracts for the shared dev login counter."""

import json
from ipaddress import ip_network
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError

NOW = 1_800_000_017  # 43 seconds remain in this window.
IP = "192.0.2.1"
ORIGIN = "https://dev.example.test"


def event(ip=IP, **headers):
    return {"headers": headers, "requestContext": {"http": {"sourceIp": ip}}}


@pytest.fixture
def limiter(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "src"))
    import login_rate_limit as rate

    db = Mock()
    monkeypatch.setenv("LOGIN_RATE_TABLE", "login_rate_limit")
    monkeypatch.setattr(rate, "time", SimpleNamespace(time=lambda: NOW))
    monkeypatch.setattr(rate, "client", {"dynamodb": db}.__getitem__)
    monkeypatch.setattr(rate, "signing_key", lambda: b"offline-test-key")
    monkeypatch.setattr(
        rate, "cloudfront_origins", lambda: [ip_network("198.51.100.0/24")]
    )
    return rate, db


@pytest.mark.parametrize(
    "operation,limit", [("password", 30), ("request", 10), ("verify", 30)]
)
def test_atomic_limit_and_next_minute(limiter, operation, limit):
    rate, db = limiter
    assert rate.guard(event(), operation) is None
    write = db.update_item.call_args.kwargs
    assert IP not in str(write)
    assert write["ConditionExpression"] == "attribute_not_exists(hits) OR hits < :limit"
    assert "ADD hits :one" in write["UpdateExpression"]
    values = write["ExpressionAttributeValues"]
    assert values[":limit"] == {"N": str(limit)}
    assert values[":one"] == {"N": "1"}
    assert values[":expires"] == {"N": str(NOW + 103)}
    db.update_item.side_effect = ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem"
    )
    blocked = rate.guard(event(), operation)
    assert blocked["statusCode"] == 429
    assert blocked["headers"]["Retry-After"] == "43"
    rate.time.time = lambda: NOW + 43
    db.update_item.side_effect = None
    assert rate.guard(event(), operation) is None
    assert db.update_item.call_args.kwargs["Key"] != write["Key"]


def test_distinct_buckets_per_source_and_operation(limiter):
    rate, db = limiter
    for ip in (IP, "192.0.2.2"):
        for operation in ("password", "request", "verify"):
            assert rate.guard(event(ip), operation) is None
    assert len({c.kwargs["Key"]["pk"]["S"] for c in db.update_item.call_args_list}) == 6


@pytest.mark.parametrize(
    "headers",
    [
        {"x-forwarded-for": "192.0.2.7, 192.0.2.1"},
        {"forwarded": "for=192.0.2.7, for=192.0.2.1, for=198.51.100.2"},
    ],
)
def test_only_cloudfront_uses_the_viewer_hop(limiter, headers):
    rate, _ = limiter
    proxy = event(**headers)
    proxy["requestContext"] = {"identity": {"sourceIp": "198.51.100.2"}}
    assert rate.visitor(proxy, NOW) == rate.visitor(event(), NOW)
    assert rate.visitor(event("192.0.2.8", **headers), NOW) == rate.visitor(
        event("192.0.2.8"), NOW
    )


def test_address_aliases_share_the_same_bucket(limiter):
    rate, _ = limiter
    assert rate.visitor(event("::ffff:192.0.2.1"), NOW) == rate.visitor(event(), NOW)
    assert rate.visitor(event("2001:db8::1"), NOW) == rate.visitor(
        event("2001:0db8::01"), NOW
    )


def test_source_receipt_is_private_and_bound_to_one_window(limiter):
    rate, _ = limiter
    assert rate.source_response(event(), ORIGIN)["statusCode"] == 403
    result = rate.source_response(event(origin=ORIGIN), ORIGIN)
    assert result["headers"]["Access-Control-Allow-Origin"] == ORIGIN
    assert IP not in result["body"]
    receipt = json.loads(result["body"])["source"]
    server = event("203.0.113.1")
    forwarded = event("203.0.113.1", **{"x-tpet-source": receipt})
    assert rate.visitor(forwarded, NOW) == rate.visitor(event(), NOW)
    assert rate.visitor(forwarded, NOW + 43) == rate.visitor(server, NOW + 43)
    forwarded["headers"]["x-tpet-source"] = receipt[:-1] + (
        "1" if receipt[-1] == "0" else "0"
    )
    assert rate.visitor(forwarded, NOW) == rate.visitor(server, NOW)


def test_missing_source_or_storage_outage_stops_login(limiter):
    rate, db = limiter
    assert rate.guard({"headers": {}}, "request")["statusCode"] == 503
    db.update_item.assert_not_called()
    db.update_item.side_effect = ClientError(
        {"Error": {"Code": "ServiceUnavailable"}}, "UpdateItem"
    )
    assert rate.guard(event(), "password")["statusCode"] == 503
