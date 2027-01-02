"""Create the dev source-signing key once, without exporting it to Terraform."""

import secrets

import boto3

session = boto3.Session(region_name="us-east-1")
if session.client("sts").get_caller_identity()["Account"] != "590183954202":
    raise SystemExit("Expected the TPET dev account")
ssm = session.client("ssm")
try:
    ssm.put_parameter(
        Name="/tpet/dev/login-rate-limit/key",
        Type="SecureString",
        Value=secrets.token_urlsafe(48),
        Overwrite=False,
        Tags=[
            {"Key": "Project", "Value": "AWS Educate TPET"},
            {"Key": "Service", "Value": "auth_service"},
            {"Key": "Environment", "Value": "dev"},
            {"Key": "Repository", "Value": "aws-educate-tw/aws-educate-tpet-backend"},
            {"Key": "ManagedBy", "Value": "bootstrap"},
        ],
    )
    print("Created dev rate-limit signing key.")
except ssm.exceptions.ParameterAlreadyExists:
    print("Existing key left unchanged.")
