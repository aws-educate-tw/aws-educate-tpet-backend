# This switch controls the dev email API and custom challenges together.
variable "email_login_enabled" {
  type    = bool
  default = false
}

variable "email_login_origin" {
  default = "https://tpet-dev.aws-educate.tw"
  validation {
    condition     = var.email_login_origin == "https://tpet-dev.aws-educate.tw" || can(regex("^http://localhost:[0-9]{4,5}$", var.email_login_origin))
    error_message = "Only the dev web application or a local dev integration build is supported."
  }
}

# The client and its trigger reference the pre-existing pool through SSM. This avoids a cycle
# with the Lambda configuration on the managed user pool and leaves both password parameters alone.
data "aws_ssm_parameter" "existing_dev_pool" {
  count           = var.environment == "dev" ? 1 : 0
  name            = "dev-aws_educate_tpet_cognito_user_pool_id"
  with_decryption = false
}

module "email_login" {
  count   = var.environment == "dev" ? 1 : 0
  source  = "./email_login"
  pool_id = nonsensitive(data.aws_ssm_parameter.existing_dev_pool[0].value)
  origin  = var.email_login_origin
  enabled = var.email_login_enabled
}

output "dev_email_login_api" {
  value = try(module.email_login[0].api_url, null)
}
