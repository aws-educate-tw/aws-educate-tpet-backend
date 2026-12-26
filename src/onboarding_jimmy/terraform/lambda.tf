data "aws_ecr_authorization_token" "token" {}

locals {
  source_path = "${path.module}/../get_onboarding"
  name        = "${var.environment}-onboarding_jimmy-get_onboarding"
  dir_sha     = sha1(join("", [for f in fileset(local.source_path, "**") : filesha1("${local.source_path}/${f}")]))
}

module "get_onboarding_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo = true
  ecr_repo        = local.name
  keep_remotely   = true
  use_image_tag   = false
  source_path     = local.source_path
  platform        = var.lambda_architecture == "arm64" ? "linux/arm64" : "linux/amd64"

  triggers = {
    dir_sha = local.dir_sha
  }
}

module "get_onboarding_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name  = local.name
  description    = "Jimmy onboarding API in ${var.environment}: GET /onboarding/jimmy"
  create_package = false
  package_type   = "Image"
  image_uri      = module.get_onboarding_image.image_uri
  architectures  = [var.lambda_architecture]
  timeout        = 10
  publish        = true

  allowed_triggers = {
    AllowExecutionFromAPIGateway = {
      service    = "apigateway"
      source_arn = "${module.api_gateway.api_execution_arn}/*/*"
    }
  }
}
