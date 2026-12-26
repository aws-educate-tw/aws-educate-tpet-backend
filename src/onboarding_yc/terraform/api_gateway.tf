module "api_gateway" {
  source  = "terraform-aws-modules/apigateway-v2/aws"
  version = "5.0.0"

  name        = "${var.environment}-onboarding_yc"
  description = "YC onboarding API in ${var.environment}"
  stage_name  = var.environment

  create_domain_name    = false
  create_domain_records = false
  create_certificate    = false

  cors_configuration = {
    allow_headers = ["content-type", "authorization"]
    allow_methods = ["GET", "OPTIONS"]
    allow_origins = ["http://localhost:3000", "https://*"]
  }

  routes = {
    "GET /onboarding/{newbie_name}" = {
      integration = {
        uri                    = module.onboarding_lambda.lambda_function_arn
        payload_format_version = "2.0"
        timeout_milliseconds   = 10000
      }
    }
  }
}
