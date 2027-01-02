# This switch controls the dev email API and custom challenges together.
variable "email_login_enabled" {
  type    = bool
  default = false
}

locals {
  preview_origin = "https://deploy-preview-139--tpet-dev-aws-educate.netlify.app"
  preview_login  = var.environment == "dev" && var.email_login_origin == local.preview_origin
}

variable "email_login_origin" {
  default = "https://tpet-dev.aws-educate.tw"
  validation {
    condition = (
      var.email_login_origin == "https://tpet-dev.aws-educate.tw" ||
      can(regex("^http://localhost:[0-9]{4,5}$", var.email_login_origin)) ||
      (var.environment == "dev" && var.email_login_origin == local.preview_origin)
    )
    error_message = "Only the dev site, its approved mobile preview or a local integration build is supported."
  }
}

# The client and its trigger reference the pre-existing pool through SSM. This avoids a cycle
# with the Lambda configuration on the managed user pool and leaves both password parameters alone.
data "aws_ssm_parameter" "existing_dev_pool" {
  count           = var.environment == "dev" ? 1 : 0
  name            = "dev-aws_educate_tpet_cognito_user_pool_id"
  with_decryption = false
}

# Read the existing ID independently to avoid a cycle through the pool triggers.
data "aws_ssm_parameter" "existing_dev_password_client" {
  count           = var.environment == "dev" ? 1 : 0
  name            = "dev-aws_educate_tpet_cognito_client_id"
  with_decryption = false
}

data "aws_cognito_user_pool_clients" "dev" {
  count        = local.prepare_login ? 1 : 0
  user_pool_id = nonsensitive(data.aws_ssm_parameter.existing_dev_pool[0].value)
}

module "email_login" {
  count   = var.environment == "dev" ? 1 : 0
  source  = "./email_login"
  pool_id = nonsensitive(data.aws_ssm_parameter.existing_dev_pool[0].value)
  origin  = var.email_login_origin
  enabled = var.email_login_enabled
  managed_clients = merge(
    { password = nonsensitive(data.aws_ssm_parameter.existing_dev_password_client[0].value) },
    var.dev_web_login_check ? { web = aws_cognito_user_pool_client.web_check[0].id } : {},
    local.preview_login ? { preview = aws_cognito_user_pool_client.preview[0].id } : {},
  )
  outline_client_id = local.prepare_login ? one([
    for i, name in data.aws_cognito_user_pool_clients.dev[0].client_names :
    data.aws_cognito_user_pool_clients.dev[0].client_ids[i] if name == "documentation-dev-outline"
  ]) : ""
}

output "dev_email_login_api" {
  value = try(module.email_login[0].api_url, null)
}

output "dev_email_login_client_id" {
  description = "Public custom-challenge client ID for the dev TPET authorizer."
  value       = try(module.email_login[0].client_id, null)
}
