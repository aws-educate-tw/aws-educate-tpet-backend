variable "aws_region" {
  description = "aws region"
}

variable "environment" {
  description = "Current environtment: prod(ap-northeast-1)/dev(us-east-1)/local-dev(us-west-2), default dev(us-east-1)"
}

variable "service_underscore" {
  description = "Current service name"
}

variable "service_hyphen" {
  description = "This variable contains the current service name, but with hyphens instead of underscores. For example: demo-service."
}
variable "domain_name" {
  description = "Domain name, for example: example.com"
  default     = "aws-educate.tw"
}

variable "lambda_architecture" {
  description = "CPU architecture for container image"
  type        = string
  default     = "x86_64"
}

variable "dev_email_login_client_id" {
  description = "Optional public client ID from the dev Cognito dev_email_login_client_id output."
  type        = string
  default     = ""
  nullable    = false
}

variable "dev_site_login_client_id" {
  description = "Optional public client ID from the approved dev Cognito dev_site_login_client_id output."
  type        = string
  default     = ""
  nullable    = false
}
