# Keep the retired dev table intact when a full module plan is applied.
removed {
  from = aws_dynamodb_table.challenge
  lifecycle {
    destroy = false
  }
}

resource "aws_dynamodb_table" "email_login_challenge" {
  name         = "email_login_challenge"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  attribute {
    name = "pk"
    type = "S"
  }
  ttl {
    attribute_name = "ttl"
    enabled        = true
  }
  tags = local.tags
}
