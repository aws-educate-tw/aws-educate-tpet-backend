variable "pool_id" { type = string }
variable "origin" { type = string }
variable "subjects" {
  type      = set(string)
  sensitive = true
}

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  name      = "dev-tpet-email-login"
  account   = data.aws_caller_identity.current.account_id
  pool_arn  = "arn:aws:cognito-idp:us-east-1:${local.account}:userpool/${var.pool_id}"
  parameter = "/tpet/dev/email-login/hmac"
  sender    = "no-reply@aws-educate.tw"
  tags      = { Service = "email_login" }
  environment = {
    POOL_ID             = var.pool_id
    CLIENT_ID           = aws_cognito_user_pool_client.email.id
    TABLE_NAME          = aws_dynamodb_table.challenge.name
    KEY_PARAMETER       = local.parameter
    ALLOWED_SUBS        = join(",", sort(tolist(var.subjects)))
    EMAIL_LOGIN_ENABLED = tostring(length(var.subjects) > 0)
  }
}

resource "aws_cognito_user_pool_client" "email" {
  name                          = local.name
  user_pool_id                  = var.pool_id
  generate_secret               = false
  explicit_auth_flows           = ["ALLOW_CUSTOM_AUTH"]
  prevent_user_existence_errors = "ENABLED"
  enable_token_revocation       = true
  access_token_validity         = 24
  id_token_validity             = 24
  refresh_token_validity        = 1
  token_validity_units {
    access_token  = "hours"
    id_token      = "hours"
    refresh_token = "days"
  }
  lifecycle {
    precondition {
      condition     = local.account == "590183954202" && data.aws_region.current.name == "us-east-1" && startswith(var.pool_id, "us-east-1_")
      error_message = "This pilot may only run in TPET dev."
    }
  }
}

output "trigger_arn" {
  value      = aws_lambda_function.login["trigger"].arn
  depends_on = [aws_lambda_permission.cognito]
}
