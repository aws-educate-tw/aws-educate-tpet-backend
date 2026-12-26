variable "aws_region" {
  type = string
}

variable "environment" {
  type = string
}

variable "lambda_architecture" {
  type    = string
  default = "arm64"
}
