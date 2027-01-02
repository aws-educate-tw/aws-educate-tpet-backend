import json
import logging
import os

import boto3
from botocore.exceptions import ClientError

from email_service import EmailService
from login_rate_limit import guard

# Initialize logger
logger = logging.getLogger()
logger.setLevel(logging.INFO)

client = boto3.client("cognito-idp")

COGNITO_CLIENT_ID = os.getenv("COGNITO_CLIENT_ID")
ENVIRONMENT = os.getenv("ENVIRONMENT")

# Define allowed origins
ALLOWED_ORIGINS = [
    "http://localhost:3000",
    "http://localhost:5500",
    "https://aws-educate.tw",
    "https://vercel.app",
]

email_service = EmailService()


def is_service_refresh(event):
    # The scheduled refresh Lambda invokes this function directly with IAM.
    # Gateway requests always have additional routing and identity metadata.
    return (
        event.keys() == {"headers", "httpMethod", "body", "requestContext"}
        and event["httpMethod"] == "POST"
        and event["headers"] == {"Content-Type": "application/json"}
        and event["requestContext"] == {"http": {"method": "POST"}}
    )


def login_failure(origin, message):
    return {
        "statusCode": 400,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
        },
        "body": json.dumps({"message": message}),
    }


def lambda_handler(event, context):
    """
    AWS Lambda handler function to authenticate a user with Cognito.

    Args:
      event (dict): Event data containing the request body with account and password.
      context (dict): Context data (unused).

    Returns:
      dict: Response object with status code, headers, and body.
    """
    # Identify if the incoming event is a prewarm request
    if event.get("action") == "PREWARM":
        logger.info("Received a prewarm request. Skipping business logic.")
        return {"statusCode": 200, "body": "Successfully warmed up"}
    try:
        # Get the origin of the request
        origin = event["headers"].get("origin")

        # Handle OPTIONS preflight request
        if event["httpMethod"] == "OPTIONS":
            return {
                "statusCode": 200,
                "headers": {
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Methods": "POST, OPTIONS",
                    "Access-Control-Allow-Headers": "Content-Type, Authorization",
                    "Access-Control-Allow-Credentials": "true",
                },
                "body": "",
            }

        # Only the dev web form supplies a signed source in the JSON envelope.
        # An invalid body must still consume the connecting peer's quota.
        if ENVIRONMENT == "dev":
            try:
                body = json.loads(event.get("body") or "{}")
            except (json.JSONDecodeError, RecursionError):
                body = None
        else:
            if event.get("body") is None:
                raise ValueError("Request body is missing")
            body = json.loads(event["body"])

        if ENVIRONMENT == "dev" and not is_service_refresh(event):
            source = body.get("login_source") if isinstance(body, dict) else None
            if isinstance(source, str):
                event = {
                    **event,
                    "headers": {**event["headers"], "x-tpet-source": source},
                }
            limited = guard(event, "password")
            if limited is not None:
                if origin:
                    limited["headers"].update(
                        {
                            "Access-Control-Allow-Origin": origin,
                            "Access-Control-Allow-Credentials": "true",
                        }
                    )
                return limited

        if ENVIRONMENT == "dev" and (
            not isinstance(body, dict)
            or not isinstance(body.get("account"), str)
            or not isinstance(body.get("password"), str)
        ):
            return login_failure(origin, "Invalid sign-in request.")

        # Initiate authentication with Cognito
        response = client.initiate_auth(
            ClientId=COGNITO_CLIENT_ID,
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": body["account"], "PASSWORD": body["password"]},
        )

        # Check if a new password is required
        if response.get("ChallengeName") == "NEW_PASSWORD_REQUIRED":
            return {
                "statusCode": 200,
                "headers": {
                    "Content-Type": "application/json",
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Credentials": "true",
                },
                "body": json.dumps(
                    {
                        "message": "New password required",
                        "challengeName": response["ChallengeName"],
                        "session": response["Session"],
                        "challengeParameters": response["ChallengeParameters"],
                    }
                ),
            }

        # Only managed login can finish MFA on the dev website.
        if ENVIRONMENT == "dev" and response.get("ChallengeName"):
            return login_failure(
                origin, "Additional verification required. Use Continue with TPET."
            )

        # Extract access token from the response
        access_token = response["AuthenticationResult"]["AccessToken"]

        # Define the domains and secure attribute based on environment
        if ENVIRONMENT in ["dev", "local-dev", "preview"]:
            domains = ["localhost", ".aws-educate.tw", ".vercel.app"]
            secure_attribute = ""
        else:
            domains = [".aws-educate.tw"]
            secure_attribute = "Secure; "

        # Calculate the expiry time (7 days in seconds)
        max_age = 7 * 24 * 60 * 60  # 7 days in seconds

        # Create the Set-Cookie headers for each domain
        set_cookie_headers = [
            f"accessToken={access_token}; Path=/; {secure_attribute}HttpOnly; SameSite=None; Domain={domain}; Max-Age={max_age}"
            for domain in domains
        ]

        # Trigger prewarm for aurora in email_service to reduce cold start latency after login
        email_service.health_check()

        # Return successful response with the access token set in cookies
        return {
            "statusCode": 200,
            "headers": {
                "Content-Type": "application/json",
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Credentials": "true",
            },
            "multiValueHeaders": {"Set-Cookie": set_cookie_headers},
            "body": json.dumps(
                {"message": "Login successful", "access_token": access_token}
            ),
        }
    except ClientError as e:
        logger.error("Cognito sign-in failed")
        if ENVIRONMENT != "dev":
            return login_failure(origin, e.response["Error"]["Message"])
        # The password form uses this exact message to show its reset step.
        if e.response.get("Error", {}).get("Code") == "PasswordResetRequiredException":
            return login_failure(origin, "Password reset required for the user")
        return login_failure(origin, "The username or password is incorrect.")
    except json.JSONDecodeError:
        logger.error("Invalid sign-in request format")
        return login_failure(origin, "Invalid JSON format in request body")
    except ValueError as e:
        logger.error("Invalid sign-in request")
        return login_failure(
            origin, "Invalid sign-in request." if ENVIRONMENT == "dev" else str(e)
        )
