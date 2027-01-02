data "aws_sns_topic" "alarm_alert" {
  name = "${var.environment}-slack-notification"
}

# SES and the SNS topic share a region. The consumer runs alongside Aurora.
resource "aws_sns_topic" "tracking" {
  provider = aws.ses
  count    = local.tracking_configured ? 1 : 0

  name = local.tracking_name
}

resource "aws_sns_topic_policy" "tracking" {
  provider = aws.ses
  count    = local.tracking_configured ? 1 : 0

  arn = aws_sns_topic.tracking[0].arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ses.amazonaws.com" }
      Action    = "sns:Publish"
      Resource  = aws_sns_topic.tracking[0].arn
      Condition = {
        StringEquals = { "AWS:SourceAccount" = data.aws_caller_identity.this.account_id }
        ArnEquals    = { "AWS:SourceArn" = aws_sesv2_configuration_set.tracking[0].arn }
      }
    }]
  })
}

resource "aws_sns_topic_subscription" "tracking" {
  provider = aws.ses
  count    = local.tracking_configured ? 1 : 0

  topic_arn = aws_sns_topic.tracking[0].arn
  protocol  = "lambda"
  endpoint  = module.email_tracking_lambda[0].lambda_function_arn

  depends_on = [module.email_tracking_lambda]
}
