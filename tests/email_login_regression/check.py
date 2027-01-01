"""SCRUM-800 manual dev check. Read README.md before testing HTTP endpoints."""

import argparse
import json
import os
import re
import stat
from http.client import HTTPSConnection

import boto3
from botocore.config import Config


class CheckFailed(Exception):
    pass


def require(condition, message):
    if not condition:
        raise CheckFailed(message)


def credentials(path):
    with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
        meta = os.fstat(file.fileno())
        require(
            stat.S_ISREG(meta.st_mode)
            and meta.st_uid == os.getuid()
            and not meta.st_mode & 0o077,
            "Use an owner-only regular file",
        )
        data = json.load(file)
    require(
        re.fullmatch(r"scrum800-test-[a-fA-F0-9]+", data["account"])
        and data["password"],
        "Expected a dedicated SCRUM-800 fixture",
    )
    return data


def request(path, payload=None, token=None):
    connection = HTTPSConnection("api.tpet.aws-educate.tw", timeout=35)
    headers = {
        "Content-Type": "application/json",
        "Origin": "https://tpet-dev.aws-educate.tw",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        connection.request(
            "POST" if payload else "GET",
            "/dev/auth/" + path,
            body=json.dumps(payload) if payload else None,
            headers=headers,
        )
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


class DevLogin:
    def __init__(self, args):
        self.args = args
        self.fixture = credentials(args.credentials)
        self.account = self.fixture["account"]
        session = boto3.Session(region_name="us-east-1")
        require(
            session.client("sts").get_caller_identity()["Account"] == "590183954202",
            "Unexpected AWS account",
        )
        # No SDK retries, especially for the one intentional negative test.
        self.idp = session.client(
            "cognito-idp", config=Config(retries={"total_max_attempts": 1})
        )
        ssm = session.client("ssm")
        self.client = ssm.get_parameter(Name="dev-aws_educate_tpet_cognito_client_id")[
            "Parameter"
        ]["Value"]
        pool = ssm.get_parameter(Name="dev-aws_educate_tpet_cognito_user_pool_id")[
            "Parameter"
        ]["Value"]
        details = self.idp.describe_user_pool_client(
            UserPoolId=pool, ClientId=self.client
        )
        require(
            details["UserPoolClient"]["ClientName"]
            == "dev-aws_educate_tpet_cognito_client",
            "Expected the original dev password client",
        )

    def login(self, *, first=False, negative=False):
        password = self.fixture["temporary_password" if first else "password"]
        if negative:
            password = "IntentionalNegativeFixtureOnly!"
            require(password != self.fixture["password"], "Invalid fixture")
        if self.args.cognito_only:
            try:
                result = self.idp.initiate_auth(
                    ClientId=self.client,
                    AuthFlow="USER_PASSWORD_AUTH",
                    AuthParameters={"USERNAME": self.account, "PASSWORD": password},
                )
            except self.idp.exceptions.NotAuthorizedException:
                if negative:
                    return
                raise
            require(not negative, "Expected invalid password rejection")
            if first:
                require(
                    result.get("ChallengeName") == "NEW_PASSWORD_REQUIRED",
                    "Missing challenge",
                )
                result = self.idp.respond_to_auth_challenge(
                    ClientId=self.client,
                    ChallengeName="NEW_PASSWORD_REQUIRED",
                    Session=result["Session"],
                    ChallengeResponses={
                        "USERNAME": self.account,
                        "NEW_PASSWORD": self.fixture["password"],
                    },
                )
            return result["AuthenticationResult"]["AccessToken"]

        status, body = request("login", {"account": self.account, "password": password})
        if negative:
            require(
                status == 400 and "access_token" not in body,
                "Expected invalid password rejection",
            )
            return
        require(status == 200, "Password login failed")
        if first:
            require(
                body.get("challengeName") == "NEW_PASSWORD_REQUIRED",
                "Missing challenge",
            )
            status, _ = request(
                "change-password",
                {
                    "account": self.account,
                    "new_password": self.fixture["password"],
                    "session": body["session"],
                },
            )
            require(status == 200, "First password change failed")
            return
        return body["access_token"]

    def verify(self, token):
        identity = self.idp.get_user(AccessToken=token)
        require(identity["Username"] == self.account, "Unexpected user")
        sub = next(
            item["Value"]
            for item in identity["UserAttributes"]
            if item["Name"] == "sub"
        )
        require(sub, "Missing subject")
        if not self.args.cognito_only:
            status, logged_in = request("is-logged-in", token=token)
            require(status == 200 and logged_in is True, "Status check failed")
            status, body = request("users/me", token=token)
            if self.args.expect_no_profile:
                require(
                    status == 404 and body.get("message") == "User not found",
                    "Expected missing profile",
                )
            else:
                require(status == 200 and body["user_id"] == sub, "Profile mismatch")
        return sub

    def check_password(self):
        initial = self.login()
        sub = self.verify(initial)
        print("PASS password login and identity")
        self.login(negative=True)
        require(self.verify(self.login()) == sub, "Different subject after retry")
        print("PASS one invalid password denied, valid retry succeeded")
        return initial, sub


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", required=True)
    parser.add_argument("--first-login", action="store_true")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--cognito-only", action="store_true")
    mode.add_argument("--http", action="store_true")
    parser.add_argument("--expect-no-profile", action="store_true")
    check = DevLogin(parser.parse_args())
    print("Dev only:", "Cognito SDK" if check.args.cognito_only else "TPET HTTP")
    if check.args.first_login:
        check.login(first=True)
        print("PASS first password challenge completed")
    baseline, subject = check.check_password()
    while True:
        try:
            action = input("Ready. Type after, password or quit: ").strip()
        except EOFError:
            return
        if action == "quit":
            return
        if action == "after":
            require(check.verify(baseline) == subject, "Old session changed")
            print("PASS baseline access token still valid")
            _, current = check.check_password()
            require(current == subject, "Subject changed")
            print("PASS same subject before and after")
        elif action == "password":
            require(check.verify(check.login()) == subject, "Subject changed")
            print("PASS fresh password login for the same subject")


if __name__ == "__main__":
    try:
        main()
    except CheckFailed as error:
        raise SystemExit(f"FAIL {error}") from None
    except Exception as error:
        # Service exception messages and payloads may include account details.
        raise SystemExit(f"FAIL {type(error).__name__}") from None
