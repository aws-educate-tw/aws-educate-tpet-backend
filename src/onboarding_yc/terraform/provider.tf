provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      "Project"     = "AWS Educate TPET"
      "Service"     = "onboarding_yc"
      "Environment" = var.environment
      "Repository"  = "aws-educate-tw/aws-educate-tpet-backend"
      "ManagedBy"   = "terraform"
    }
  }
}
