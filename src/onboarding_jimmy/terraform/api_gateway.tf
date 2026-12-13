module "api_gateway" {
  source  = "terraform-aws-modules/apigateway-v2/aws"
  version = "6.1.0"

  name               = "${var.environment}-onboarding_jimmy"
  description        = "Jimmy onboarding API in ${var.environment}"
  stage_name         = var.environment
  create_domain_name = false

  cors_configuration = {
    allow_headers = ["content-type"]
    allow_methods = ["GET", "OPTIONS"]
    allow_origins = ["http://localhost:3000", "https://*"]
  }

  routes = {
    "GET /onboarding/jimmy" = {
      integration = {
        uri                    = module.get_onboarding_lambda.lambda_function_arn
        type                   = "AWS_PROXY"
        payload_format_version = "2.0"
        timeout_milliseconds   = 10000
      }
    }
  }
}
