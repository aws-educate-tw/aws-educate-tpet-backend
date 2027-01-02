# Run with terraform test -var-file=dev.tfvars. All providers are mocked.
# Target the two ends of the event pipeline to avoid unrelated Docker builds.
mock_provider "aws" {
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{}" }
  }
}

mock_provider "aws" {
  alias = "ses"
}

mock_provider "random" {}
mock_provider "local" {}
mock_provider "external" {}
mock_provider "null" {}
mock_provider "docker" {}

override_module {
  target = module.aurora_postgresql_v2
  outputs = {
    cluster_arn                = "arn:aws:rds:us-east-1:123456789012:cluster:example"
    cluster_master_user_secret = [{ secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:example" }]
  }
}

override_data {
  target = data.aws_availability_zones.available
  values = { names = ["us-east-1a", "us-east-1b"] }
}

override_data {
  target = data.aws_caller_identity.this
  values = { account_id = "123456789012" }
}

run "disabled_by_default" {
  command = plan
  plan_options {
    target = [aws_sesv2_configuration_set_event_destination.tracking, aws_cloudwatch_event_target.expire_tracking]
  }
  assert {
    condition = (
      length(aws_sesv2_configuration_set.tracking) == 0 &&
      length(aws_sns_topic.tracking) == 0 &&
      length(module.email_tracking_lambda) == 0 &&
      length(aws_cloudwatch_event_rule.expire_tracking) == 0
    )
    error_message = "The default deployment must not create any tracking resources."
  }
}

run "requires_explicit_retention" {
  command = plan
  plan_options {
    target = [aws_sesv2_configuration_set_event_destination.tracking, aws_cloudwatch_event_target.expire_tracking]
  }
  variables {
    enable_open_tracking = true
  }
  expect_failures = [var.open_tracking_retention_days]
}

run "retention_must_exceed_the_ses_window" {
  command = plan
  plan_options {
    target = [aws_sesv2_configuration_set_event_destination.tracking, aws_cloudwatch_event_target.expire_tracking]
  }
  variables {
    enable_open_tracking         = true
    open_tracking_retention_days = 60
  }
  expect_failures = [var.open_tracking_retention_days]
}

run "enabled" {
  command = plan
  plan_options {
    target = [aws_sesv2_configuration_set_event_destination.tracking, aws_cloudwatch_event_target.expire_tracking]
  }
  variables {
    enable_open_tracking         = true
    open_tracking_retention_days = 90
  }
  assert {
    condition = (
      length(module.email_tracking_lambda) == 1 &&
      aws_sns_topic_subscription.tracking[0].protocol == "lambda" &&
      one(aws_sesv2_configuration_set_event_destination.tracking[0].event_destination).enabled &&
      toset(one(aws_sesv2_configuration_set_event_destination.tracking[0].event_destination).matching_event_types) == toset(["OPEN", "DELIVERY", "BOUNCE"])
    )
    error_message = "Publish only opens, deliveries and bounces to the tracking Lambda through SNS."
  }
  assert {
    condition = (
      aws_cloudwatch_event_rule.expire_tracking[0].schedule_expression == "rate(1 day)" &&
      jsondecode(aws_cloudwatch_event_target.expire_tracking[0].input).action == "EXPIRE"
    )
    error_message = "The cleanup schedule must request expiration once a day."
  }
}

run "paused_with_retention" {
  command = plan
  plan_options {
    target = [aws_sesv2_configuration_set_event_destination.tracking, aws_cloudwatch_event_target.expire_tracking]
  }
  variables {
    enable_open_tracking         = false
    open_tracking_retention_days = 90
  }
  assert {
    condition = (
      length(aws_sns_topic_subscription.tracking) == 1 &&
      length(aws_cloudwatch_event_target.expire_tracking) == 1 &&
      one(aws_sesv2_configuration_set_event_destination.tracking[0].event_destination).enabled
    )
    error_message = "Pausing new sends must keep ingestion and cleanup active for earlier messages."
  }
}
