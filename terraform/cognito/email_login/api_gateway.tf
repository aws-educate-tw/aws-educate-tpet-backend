resource "aws_apigatewayv2_api" "email" {
  name          = local.name
  protocol_type = "HTTP"
  tags          = local.tags
}

resource "aws_apigatewayv2_integration" "email" {
  api_id                 = aws_apigatewayv2_api.email.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.login["api"].invoke_arn
  payload_format_version = "2.0"
  timeout_milliseconds   = 29000
}

resource "aws_apigatewayv2_route" "email" {
  for_each  = toset(["request", "preview", "verify"])
  api_id    = aws_apigatewayv2_api.email.id
  route_key = "POST /${each.key}"
  target    = "integrations/${aws_apigatewayv2_integration.email.id}"
}

resource "aws_apigatewayv2_stage" "dev" {
  api_id      = aws_apigatewayv2_api.email.id
  name        = "dev"
  auto_deploy = true
  default_route_settings {
    throttling_burst_limit = 5
    throttling_rate_limit  = 2
  }
  tags = local.tags
}

resource "aws_lambda_permission" "gateway" {
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.login["api"].function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.email.execution_arn}/dev/POST/*"
}

output "api_url" {
  value = aws_apigatewayv2_stage.dev.invoke_url
}
