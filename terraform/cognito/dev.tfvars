aws_region         = "us-east-1"
environment        = "dev"
service_underscore = "cognito"
service_hyphen     = "cognito"
domain_name        = "aws-educate.tw"

# Keep the existing dev pilot and its original clients. Publish the website
# before moving email links from the local lab to the canonical origin.
dev_managed_login   = "active"
dev_web_login_check = true
email_login_enabled = true
email_login_origin  = "https://deploy-preview-139--tpet-dev-aws-educate.netlify.app"
