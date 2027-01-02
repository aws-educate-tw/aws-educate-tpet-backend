variable "managed_clients" {
  description = "Active dev Cognito app client IDs by login route."
  type        = map(string)
}

data "aws_sns_topic" "alarm_alert" {
  name = "dev-slack-notification"
}

resource "aws_cloudwatch_log_group" "login" {
  for_each          = local.functions
  name              = "/aws/lambda/${local.name}-${each.key}"
  retention_in_days = 7
  tags              = local.tags
}

resource "aws_cloudwatch_metric_alarm" "delivery_errors" {
  alarm_name          = "${local.name}-errors"
  alarm_description   = "Check email login API and async delivery failures."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.login["api"].function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = [data.aws_sns_topic.alarm_alert.arn]
  ok_actions          = [data.aws_sns_topic.alarm_alert.arn]
  tags                = local.tags
}

locals {
  email_verification = {
    namespace   = "TPET/Dev/Login"
    metric_name = "EmailVerificationSuccess"
    dimensions  = {}
  }
  sign_in_metrics = merge({
    for route, client_id in var.managed_clients : route => {
      namespace   = "AWS/Cognito"
      metric_name = "SignInSuccesses"
      dimensions  = { UserPool = var.pool_id, UserPoolClient = client_id }
    }
  }, { email = local.email_verification })
}

# One 0/1 sample per OTP or Magic Link verification, including errors before Cognito.
# No default value: idle minutes must not add attempts to SampleCount.
resource "aws_cloudwatch_log_metric_filter" "email_verification" {
  name           = "${local.name}-verification"
  log_group_name = aws_cloudwatch_log_group.login["api"].name
  pattern        = "{ $.email_verification_success = * }"

  metric_transformation {
    namespace = local.email_verification.namespace
    name      = local.email_verification.metric_name
    value     = "$.email_verification_success"
    unit      = "Count"
  }
}

resource "aws_cloudwatch_metric_alarm" "sign_in_failure_rate" {
  for_each            = local.sign_in_metrics
  alarm_name          = "[P1][dev][TPET] - ${each.key} sign-in failure rate >= 50%"
  alarm_description   = "At least half of 10 or more ${each.key} sign-in attempts failed in 10 minutes. Check Cognito throttling and dev login errors."
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 50
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = [data.aws_sns_topic.alarm_alert.arn]
  ok_actions          = [data.aws_sns_topic.alarm_alert.arn]
  tags                = local.tags

  metric_query {
    id          = "failure_rate"
    expression  = "IF(attempts >= 10, 100 * (attempts - successes) / attempts, 0)"
    return_data = true
  }

  dynamic "metric_query" {
    for_each = { attempts = "SampleCount", successes = "Sum" }
    content {
      id          = metric_query.key
      return_data = false
      metric {
        namespace   = each.value.namespace
        metric_name = each.value.metric_name
        dimensions  = each.value.dimensions
        period      = 600
        stat        = metric_query.value
      }
    }
  }
}
