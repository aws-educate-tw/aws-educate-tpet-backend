locals {
  default_tags = {
    Project     = "AWS Educate TPET"
    Service     = var.service_underscore
    Environment = var.environment
    Repository  = "aws-educate-tw/aws-educate-tpet-backend"
    ManagedBy   = "terraform"
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = local.default_tags
  }
}

# send_email/ses.py uses the verified identities in Tokyo in every environment.
provider "aws" {
  alias  = "ses"
  region = "ap-northeast-1"

  default_tags {
    tags = local.default_tags
  }
}
