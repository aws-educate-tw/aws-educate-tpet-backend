locals {
  tracking_configured = var.open_tracking_retention_days > 60
  tracking_name       = "${var.environment}-${var.service_hyphen}-open-tracking-${random_string.this.result}"
}

# The sender selects this configuration set for eligible messages only.
resource "aws_sesv2_configuration_set" "tracking" {
  provider = aws.ses
  count    = local.tracking_configured ? 1 : 0

  configuration_set_name = local.tracking_name
}

resource "aws_sesv2_configuration_set_event_destination" "tracking" {
  provider = aws.ses
  count    = local.tracking_configured ? 1 : 0

  configuration_set_name = aws_sesv2_configuration_set.tracking[0].configuration_set_name
  event_destination_name = "email-tracking"

  event_destination {
    enabled              = true
    matching_event_types = ["OPEN", "DELIVERY", "BOUNCE"]

    sns_destination {
      topic_arn = aws_sns_topic.tracking[0].arn
    }
  }

  depends_on = [aws_sns_topic_policy.tracking, aws_sns_topic_subscription.tracking]
}
