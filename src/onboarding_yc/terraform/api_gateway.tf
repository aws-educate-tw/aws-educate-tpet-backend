resource "aws_apigatewayv2_api" "onboarding" {
  name          = "onboarding-api-yc"
  protocol_type = "HTTP"

  cors_configuration {
    allow_headers = ["content-type", "authorization"]
    allow_methods = ["GET", "OPTIONS"]
    allow_origins = ["*"]
  }
}

resource "aws_apigatewayv2_integration" "lambda" {
  api_id                 = aws_apigatewayv2_api.onboarding.id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.onboarding_lambda.lambda_function_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "get_onboarding" {
  api_id    = aws_apigatewayv2_api.onboarding.id
  route_key = "GET /onboarding/{newbie_name}"
  target    = "integrations/${aws_apigatewayv2_integration.lambda.id}"
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.onboarding.id
  name        = var.environment
  auto_deploy = true
}
