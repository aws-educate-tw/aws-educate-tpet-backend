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

variable "dynamodb_table" {
  description = "Current service's DynamoDB table name"
}

variable "run_dynamodb_table" {
  description = "Current service's Run DynamoDB table name"
}

variable "pagination_state_dynamodb_table" {
  description = "Current service's Pagination state DynamoDB table name"
}

variable "enable_pitr" {
  description = "Enable Point-In-Time Recovery for DynamoDB tables"
  type        = bool
}

variable "enable_deletion_protection_for_dynamodb_table" {
  description = "Enable deletion protection for DynamoDB tables"
  type        = bool
}

variable "lambda_architecture" {
  description = "CPU architecture for container image"
  type        = string
  default     = "x86_64"
}

variable "database_name" {
  description = "RDS Aurora PostgreSQL Database name"
  type        = string
}

variable "rds_engine_version" {
  description = "RDS Aurora PostgreSQL engine version"
  type        = string
}

variable "bucket_name" {
  description = "S3 bucket name for TPET (without environment prefix)"
  type        = string
  default     = "aws-educate-tpet-bucket"
}

variable "private_bucket_name" {
  description = "S3 private bucket name for TPET (without environment prefix)"
  type        = string
  default     = "aws-educate-tpet-private-bucket"
}

variable "enable_open_tracking" {
  description = "Allow senders to opt in to open tracking after the recipient notice and retention period have been approved."
  type        = bool
  default     = false
  nullable    = false
}

variable "open_tracking_retention_days" {
  description = "Approved retention for new attempts. Keep this configured when stopping new sends so ingestion and cleanup continue. Zero removes the tracking infrastructure."
  type        = number
  default     = 0
  nullable    = false

  validation {
    condition = (
      (var.open_tracking_retention_days == 0 && !var.enable_open_tracking) ||
      (var.open_tracking_retention_days > 60 && floor(var.open_tracking_retention_days) == var.open_tracking_retention_days)
    )
    error_message = "Specify a whole number of days beyond the SES 60-day tracking window, or zero when tracking is disabled."
  }
}
