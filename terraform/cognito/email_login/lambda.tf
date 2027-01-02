# Plan against the actual auth-service dependencies before switching the HTTP handler.
data "aws_dynamodb_table" "login_rate_limit" {
  name = "login_rate_limit"
  lifecycle {
    postcondition {
      condition     = self.hash_key == "pk" && (self.range_key == null || self.range_key == "") && one(self.ttl).enabled && one(self.ttl).attribute_name == "ttl"
      error_message = "Deploy the dev auth-service counter table with only the pk partition key first."
    }
  }
}

data "aws_ssm_parameter" "login_rate_key" {
  name            = "/tpet/dev/login-rate-limit/key"
  with_decryption = false
  lifecycle {
    postcondition {
      condition     = self.type == "SecureString"
      error_message = "Run scripts/bootstrap_login_limit_key.py in the dev account first."
    }
  }
}

locals {
  functions = {
    api     = { timeout = 28, memory = 256 }
    trigger = { timeout = 5, memory = 512 }
  }
  zip = "${path.module}/lambda_function.zip"
}

resource "aws_lambda_function" "login" {
  for_each         = local.functions
  function_name    = "${local.name}-${each.key}"
  filename         = local.zip
  source_code_hash = fileexists(local.zip) ? filebase64sha256(local.zip) : null
  role             = aws_iam_role.login[each.key].arn
  handler          = "${each.key}.lambda_handler"
  runtime          = "python3.12"
  architectures    = ["arm64"]
  timeout          = each.value.timeout
  memory_size      = each.value.memory
  environment {
    variables = merge(local.environment, each.key == "api" ? {
      LOGIN_ORIGIN     = var.origin
      LOGIN_RATE_TABLE = data.aws_dynamodb_table.login_rate_limit.name
      LOGIN_RATE_KEY   = data.aws_ssm_parameter.login_rate_key.name
      SENDER           = local.sender
      SES_REGION       = "ap-northeast-1"
      } : {}, each.key == "trigger" && var.outline_client_id != "" ? {
      OUTLINE_CLIENT_ID = var.outline_client_id
      } : {}, each.key == "trigger" && contains(keys(var.managed_clients), "web") ? {
      WEB_CLIENT_ID = var.managed_clients.web
      } : {}, each.key == "trigger" && contains(keys(var.managed_clients), "preview") ? {
      PREVIEW_CLIENT_ID = var.managed_clients.preview
    } : {})
  }
  tags       = local.tags
  depends_on = [aws_cloudwatch_log_group.login, aws_iam_role_policy.login]
  lifecycle {
    precondition {
      condition     = fileexists(local.zip)
      error_message = "Run python email_login/package.py from terraform/cognito before planning dev."
    }
    precondition {
      condition     = (!var.enabled && var.outline_client_id == "") || alltrue([for account in ["surveycake", "postman"] : contains(local.service_accounts, account)])
      error_message = "The dev service registry must include both automated token refresh accounts."
    }
  }
}

resource "aws_lambda_function_event_invoke_config" "delivery" {
  function_name                = aws_lambda_function.login["api"].function_name
  maximum_event_age_in_seconds = 60
  maximum_retry_attempts       = 0
}

resource "aws_lambda_permission" "cognito" {
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.login["trigger"].function_name
  principal      = "cognito-idp.amazonaws.com"
  source_arn     = local.pool_arn
  source_account = local.account
}
