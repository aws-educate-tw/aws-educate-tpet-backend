provider "aws" {
  region = var.aws_region
  default_tags {
    tags = {
      "Project"     = "AWS Educate TPET"
      "Service"     = "onboarding_jimmy"
      "Environment" = var.environment
      "ManagedBy"   = "terraform"
    }
  }
}

provider "docker" {
  registry_auth {
    address  = data.aws_ecr_authorization_token.token.proxy_endpoint
    username = data.aws_ecr_authorization_token.token.user_name
    password = data.aws_ecr_authorization_token.token.password
  }
}
