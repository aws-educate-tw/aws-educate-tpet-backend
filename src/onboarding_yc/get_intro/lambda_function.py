import json

INTRO = {
    "name": "YC Chen",
    "nickname": "YC",
    "role": "Backend Developer",
    "team": "TPET",
    "introduction": "Hi, I'm YC. Nice to meet you!",
    "skills": ["Python", "AWS"],
    "hobbies": ["睡覺", "吃飯"],
}


def build_response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, ensure_ascii=False),
    }


def lambda_handler(event, context):
    path_params = event.get("pathParameters") or {}
    newbie_name = (path_params.get("newbie_name") or "").lower()

    if newbie_name != "yc":
        return build_response(404, {"message": "Newbie not found"})

    return build_response(200, INTRO)
