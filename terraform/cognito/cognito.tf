variable "dev_managed_login" {
  type        = string
  default     = "off"
  description = "Prepare the dev guard and legacy style before enabling additional first factors."
  validation {
    condition     = var.dev_managed_login == "off" || (var.environment == "dev" && contains(["prepare", "active"], var.dev_managed_login))
    error_message = "The managed login pilot is restricted to dev."
  }
}

locals {
  prepare_login  = var.environment == "dev" && var.dev_managed_login != "off"
  active_login   = var.environment == "dev" && var.dev_managed_login == "active"
  dev_login_host = local.active_login ? "tpet-outline-dev-${data.aws_caller_identity.dev[0].account_id}.auth.us-east-1.amazoncognito.com" : null
}

resource "aws_cognito_user_pool" "aws_educate_tpet_cognito_user_pool" {
  name                = "${var.environment}-aws_educate_tpet_cognito_user_pool"
  alias_attributes    = ["email"]
  mfa_configuration   = "OPTIONAL"
  deletion_protection = "ACTIVE"
  user_pool_tier      = local.prepare_login ? "ESSENTIALS" : null

  dynamic "email_configuration" {
    for_each = data.aws_sesv2_email_identity.dev_login
    content {
      email_sending_account = "DEVELOPER"
      source_arn            = email_configuration.value.arn
      from_email_address    = "no-reply@${var.domain_name}"
    }
  }

  dynamic "sign_in_policy" {
    for_each = var.environment == "dev" ? [1] : []
    content {
      allowed_first_auth_factors = local.active_login ? ["PASSWORD", "EMAIL_OTP", "WEB_AUTHN"] : ["PASSWORD"]
    }
  }

  dynamic "web_authn_configuration" {
    for_each = local.active_login ? [1] : []
    content {
      relying_party_id  = local.dev_login_host
      user_verification = "required"
    }
  }

  dynamic "lambda_config" {
    for_each = module.email_login
    content {
      pre_authentication             = local.prepare_login ? lambda_config.value.trigger_arn : null
      define_auth_challenge          = lambda_config.value.trigger_arn
      create_auth_challenge          = lambda_config.value.trigger_arn
      verify_auth_challenge_response = lambda_config.value.trigger_arn
    }
  }
  software_token_mfa_configuration {
    enabled = true
  }

  # Set password policy to not require password change on first login
  password_policy {
    minimum_length                   = 6
    require_lowercase                = false
    require_numbers                  = false
    require_symbols                  = false
    require_uppercase                = false
    temporary_password_validity_days = 180
  }
}

data "aws_caller_identity" "dev" {
  count = local.prepare_login ? 1 : 0
}

# Keep the legacy client's hosted page available without changing its auth flows.
resource "aws_cognito_managed_login_branding" "legacy" {
  count                       = local.prepare_login ? 1 : 0
  user_pool_id                = aws_cognito_user_pool.aws_educate_tpet_cognito_user_pool.id
  client_id                   = aws_cognito_user_pool_client.aws_educate_tpet_cognito_client.id
  use_cognito_provided_values = true
}

resource "aws_cognito_user_pool_client" "aws_educate_tpet_cognito_client" {
  name                                 = "${var.environment}-aws_educate_tpet_cognito_client"
  allowed_oauth_flows_user_pool_client = true
  generate_secret                      = false
  allowed_oauth_scopes                 = ["aws.cognito.signin.user.admin", "email", "openid", "profile"]
  allowed_oauth_flows                  = ["implicit", "code"]
  explicit_auth_flows                  = ["USER_PASSWORD_AUTH"]
  prevent_user_existence_errors        = var.environment == "dev" ? "ENABLED" : null
  supported_identity_providers         = ["COGNITO"]

  user_pool_id  = aws_cognito_user_pool.aws_educate_tpet_cognito_user_pool.id
  callback_urls = ["https://tpet.${var.domain_name}"]
  logout_urls   = ["https://tpet.${var.domain_name}"]

  access_token_validity = 24
  id_token_validity     = 24
  token_validity_units {
    access_token  = "hours"
    id_token      = "hours"
    refresh_token = "days"
  }
}
