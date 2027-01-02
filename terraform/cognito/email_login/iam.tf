resource "aws_iam_role" "login" {
  for_each = local.functions
  name     = "${local.name}-${each.key}"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
  tags = local.tags
}

resource "aws_iam_role_policy" "login" {
  for_each = local.functions
  name     = local.name
  role     = aws_iam_role.login[each.key].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.login[each.key].arn}:*"
      },
      {
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:UpdateItem"]
        Resource = aws_dynamodb_table.email_login_challenge.arn
      },
      {
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = "arn:aws:ssm:us-east-1:${local.account}:parameter${local.parameter}"
      },
      {
        Effect   = "Allow"
        Action   = "cognito-idp:AdminGetUser"
        Resource = local.pool_arn
      }
      ], each.key == "api" ? [
      {
        Effect   = "Allow"
        Action   = "dynamodb:UpdateItem"
        Resource = "arn:aws:dynamodb:us-east-1:${local.account}:table/${local.rate_table}"
      },
      {
        Effect   = "Allow"
        Action   = "ssm:GetParameter"
        Resource = "arn:aws:ssm:us-east-1:${local.account}:parameter${local.rate_key}"
      },
      {
        Effect   = "Allow"
        Action   = "lambda:InvokeFunction"
        Resource = "arn:aws:lambda:us-east-1:${local.account}:function:${local.name}-api"
      }
      ] : [], each.key == "api" ? [
      {
        Effect    = "Allow"
        Action    = "ses:SendEmail"
        Resource  = "arn:aws:ses:ap-northeast-1:${local.account}:identity/aws-educate.tw"
        Condition = { StringEquals = { "ses:FromAddress" = local.sender } }
      }
    ] : [])
  })
}
