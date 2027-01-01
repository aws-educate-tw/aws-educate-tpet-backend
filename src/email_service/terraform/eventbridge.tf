# Create EventBridge scheduler group for scheduled emails
# Schedules in this group are created at runtime by create_email (one per scheduled run), not by Terraform
resource "aws_scheduler_schedule_group" "scheduled_email" {
  name = "${var.environment}-${var.service_underscore}-scheduled-email"
}

resource "aws_cloudwatch_event_rule" "expire_tracking" {
  count = local.tracking_configured ? 1 : 0

  name                = "${local.tracking_name}-expire"
  description         = "Purge expired TPET email tracking records daily"
  schedule_expression = "rate(1 day)"
}

resource "aws_cloudwatch_event_target" "expire_tracking" {
  count = local.tracking_configured ? 1 : 0

  rule  = aws_cloudwatch_event_rule.expire_tracking[0].name
  arn   = module.email_tracking_lambda[0].lambda_function_arn
  input = jsonencode({ action = "EXPIRE" })
}
