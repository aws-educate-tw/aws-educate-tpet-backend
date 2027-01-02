data "aws_ecr_authorization_token" "token" {
}

data "aws_caller_identity" "this" {}

# Get cognito info
data "aws_ssm_parameter" "aws_educate_tpet_cognito_user_pool_id" {
  name = "${var.environment}-aws_educate_tpet_cognito_user_pool_id"
}

data "aws_ssm_parameter" "aws_educate_tpet_cognito_client_id" {
  name = "${var.environment}-aws_educate_tpet_cognito_client_id"
}

# Verify explicitly pinned IDs against pool metadata, without reading client secrets.
data "aws_cognito_user_pool_clients" "dev" {
  count        = var.dev_email_login_client_id != "" || var.dev_site_login_client_id != "" ? 1 : 0
  user_pool_id = data.aws_ssm_parameter.aws_educate_tpet_cognito_user_pool_id.value

  lifecycle {
    precondition {
      condition     = var.environment == "dev" && var.aws_region == "us-east-1" && data.aws_caller_identity.this.account_id == "590183954202"
      error_message = "Additional TPET clients are restricted to the dev pool in us-east-1."
    }
    postcondition {
      condition = (
        (var.dev_email_login_client_id == "" || lookup(zipmap(self.client_ids, self.client_names), var.dev_email_login_client_id, "") == "dev-tpet-email-login") &&
        (var.dev_site_login_client_id == "" || contains(
          ["dev-tpet-web-shared", "dev-tpet-web-preview-139"],
          lookup(zipmap(self.client_ids, self.client_names), var.dev_site_login_client_id, "")
        ))
      )
      error_message = "Each pinned ID must match its intended TPET dev client."
    }
  }
}

resource "random_string" "this" {
  length  = 4
  special = false
  lower   = true
  upper   = false
}

locals {
  source_path                                       = path.module
  lambda_authorizer_function_name_and_ecr_repo_name = "${var.environment}-${var.service_underscore}-lambda_authorizer-${random_string.this.result}"
  path_include                                      = ["**"]
  path_exclude                                      = ["**/__pycache__/**"]
  files_include                                     = setunion([for f in local.path_include : fileset(local.source_path, f)]...)
  files_exclude                                     = setunion([for f in local.path_exclude : fileset(local.source_path, f)]...)
  files                                             = sort(setsubtract(local.files_include, local.files_exclude))
  dir_sha                                           = sha1(join("", [for f in local.files : filesha1("${local.source_path}/${f}")]))
}

provider "docker" {
  registry_auth {
    address  = format("%v.dkr.ecr.%v.amazonaws.com", data.aws_caller_identity.this.account_id, var.aws_region)
    username = data.aws_ecr_authorization_token.token.user_name
    password = data.aws_ecr_authorization_token.token.password
  }
}


####################################
####################################
####################################
# Lambda Authorizer ################
####################################
####################################
####################################

module "lambda_authorizer_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name  = local.lambda_authorizer_function_name_and_ecr_repo_name
  description    = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: API Gateway custom Authorizer"
  create_package = false
  timeout        = 300

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = module.lambda_authorizer_docker_image.image_uri

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = merge(
    {
      "ENVIRONMENT"          = var.environment
      "SERVICE"              = var.service_underscore
      "CURRENT_AWS_REGION"   = var.aws_region
      "COGNITO_USER_POOL_ID" = data.aws_ssm_parameter.aws_educate_tpet_cognito_user_pool_id.value
      "COGNITO_CLIENT_ID"    = data.aws_ssm_parameter.aws_educate_tpet_cognito_client_id.value
    },
    var.environment == "dev" ? {
      COGNITO_EMAIL_CLIENT_ID = var.dev_email_login_client_id
      COGNITO_SITE_CLIENT_ID  = var.dev_site_login_client_id
    } : {}
  )

  allowed_triggers = {
    AllowExecutionFromAPIGateway = {
      service    = "apigateway"
      source_arn = "arn:aws:execute-api:${var.aws_region}:${data.aws_caller_identity.this.account_id}:*/*/*/*"
    }
    AllowExecutionFromAPIGatewayAuthorizer = {
      service    = "apigateway"
      source_arn = "arn:aws:execute-api:${var.aws_region}:${data.aws_caller_identity.this.account_id}:*/authorizers/*"
    }
  }

  tags = {
    "Prewarm" = "true"
  }
  ######################
  # Additional policies
  ######################

}

module "lambda_authorizer_docker_image" {
  platform = var.lambda_architecture == "arm64" ? "linux/arm64" : "linux/amd64"

  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = false
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.lambda_authorizer_function_name_and_ecr_repo_name
  ecr_repo_lifecycle_policy = jsonencode({
    "rules" : [
      {
        "rulePriority" : 1,
        "description" : "Keep only the last 10 images",
        "selection" : {
          "tagStatus" : "any",
          "countType" : "imageCountMoreThan",
          "countNumber" : 10
        },
        "action" : {
          "type" : "expire"
        }
      }
    ]
  })

  # docker_campaign_path = "${local.source_path}/path/to/Dockercampaign" # set `docker_campaign_path` If your Dockercampaign is not in `source_path`
  source_path = "${local.source_path}/lambda_authorizer/" # Remember to change
  triggers = {
    dir_sha = local.dir_sha
  }

}
