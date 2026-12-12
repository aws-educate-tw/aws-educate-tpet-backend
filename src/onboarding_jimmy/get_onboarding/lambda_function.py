import json
import logging

logger = logging.getLogger()
logger.setLevel(logging.INFO)

ONBOARDING_INFO = {
    "name": "Jimmy Chu",
    "nickname": "Pupu",
    "role": "Frontend Developer",
    "team": "TPET",
    "hobbies": ["dance", "sleep"],
}


def lambda_handler(event, context):
    logger.info("Get onboarding info for jimmy")

    return {
        "statusCode": 200,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(ONBOARDING_INFO),
    }
