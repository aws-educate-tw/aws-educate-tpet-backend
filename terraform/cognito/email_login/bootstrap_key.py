"""Create the pilot signing key once, outside Terraform and its state."""

import secrets

import boto3

session = boto3.Session(region_name="us-east-1")
if session.client("sts").get_caller_identity()["Account"] != "590183954202":
    raise SystemExit("Expected the TPET AWS account")
ssm = session.client("ssm")
try:
    ssm.put_parameter(
        Name="/tpet/dev/email-login/hmac",
        Description="Dev-only TPET email sign-in HMAC key",
        Value=secrets.token_urlsafe(48),
        Type="SecureString",
        Overwrite=False,
        Tags=[
            {"Key": "Project", "Value": "AWS Educate TPET"},
            {"Key": "Service", "Value": "email_login"},
            {"Key": "Environment", "Value": "dev"},
            {"Key": "Repository", "Value": "aws-educate-tw/aws-educate-tpet-backend"},
            {"Key": "ManagedBy", "Value": "bootstrap"},
        ],
    )
    print("Dev SecureString initialized.")
except ssm.exceptions.ParameterAlreadyExists:
    print("Dev SecureString already present. No change.")
