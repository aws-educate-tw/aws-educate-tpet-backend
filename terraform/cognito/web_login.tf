# SCRUM-808. The website may verify a passkey before it can open a TPET session.
variable "dev_web_login_check" {
  type    = bool
  default = false
  validation {
    condition     = !var.dev_web_login_check || (var.environment == "dev" && var.dev_managed_login == "active")
    error_message = "The localhost check needs the active dev managed login."
  }
}

variable "dev_site_passkey" {
  type        = bool
  default     = false
  description = "Register the existing TPET dev login page after the website change is reviewed."
  validation {
    condition     = !var.dev_site_passkey || (var.dev_web_login_check && local.active_login && var.aws_region == "us-east-1")
    error_message = "The website callbacks require the existing dev web client in us-east-1."
  }
}

variable "dev_site_signin" {
  type        = bool
  default     = false
  description = "After Phase 1 approval, restrict the dev web client to the published TPET site."
  validation {
    condition     = !var.dev_site_signin || var.dev_site_passkey
    error_message = "Shared sign-in requires the reviewed website callbacks."
  }
}

resource "aws_cognito_user_pool_client" "web_check" {
  count                                = var.dev_web_login_check ? 1 : 0
  name                                 = "dev-tpet-web-shared"
  user_pool_id                         = nonsensitive(data.aws_ssm_parameter.existing_dev_pool[0].value)
  generate_secret                      = true
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", "email"]
  supported_identity_providers         = ["COGNITO"]
  explicit_auth_flows                  = ["ALLOW_USER_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
  callback_urls = concat(
    var.dev_site_signin ? [] : ["http://localhost:3820/callback", "http://localhost:3820/registered"],
    var.dev_site_passkey ? [
      "https://tpet-dev.aws-educate.tw/login/passkey/callback",
      "https://tpet-dev.aws-educate.tw/login/passkey/registered",
    ] : []
  )
  logout_urls                   = var.dev_site_signin ? ["https://tpet-dev.aws-educate.tw/login"] : ["http://localhost:3820/"]
  read_attributes               = ["email", "email_verified"]
  prevent_user_existence_errors = "ENABLED"
  enable_token_revocation       = true
  access_token_validity         = var.dev_site_signin ? 60 : 5
  id_token_validity             = 5
  refresh_token_validity        = 1
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }
}

output "dev_site_login_client_id" {
  description = "Pin this public ID in the dev authorizer only after removing localhost callbacks."
  value       = var.dev_site_signin ? aws_cognito_user_pool_client.web_check[0].id : null
}

resource "aws_cognito_managed_login_branding" "web_check" {
  count        = var.dev_web_login_check ? 1 : 0
  user_pool_id = aws_cognito_user_pool_client.web_check[0].user_pool_id
  client_id    = aws_cognito_user_pool_client.web_check[0].id
  depends_on   = [module.email_login]

  settings = jsonencode({
    categories = { global = { colorSchemeMode = "LIGHT" } }
    components = {
      primaryButton  = { lightMode = { defaults = { backgroundColor = "0b304bff", textColor = "ffffffff" } } }
      pageBackground = { image = { enabled = false }, lightMode = { color = "f4f7faff" } }
    }
  })
}
