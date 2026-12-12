variable "aws_region" {
  description = "AWS region"
}

variable "environment" {
  description = "Current environment: prod / dev / local-dev"
}

variable "lambda_architecture" {
  description = "CPU architecture for container image"
  type        = string
  default     = "x86_64"
}
