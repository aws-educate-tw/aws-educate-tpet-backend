# Native OTP uses the pool's own delivery settings, independently of the
# custom email Lambda in Tokyo. The shared domain belongs to the email stack.
data "aws_sesv2_email_identity" "dev_login" {
  count          = local.active_login ? 1 : 0
  email_identity = var.domain_name

  lifecycle {
    precondition {
      condition     = var.aws_region == "us-east-1" && var.domain_name == "aws-educate.tw" && data.aws_caller_identity.dev[0].account_id == "590183954202"
      error_message = "Use the approved dev account, region and sending domain for native email sign-in."
    }
    postcondition {
      condition     = self.verification_status == "SUCCESS" && self.verified_for_sending_status
      error_message = "Verify the shared sending domain in us-east-1 before enabling native email OTP."
    }
  }
}
