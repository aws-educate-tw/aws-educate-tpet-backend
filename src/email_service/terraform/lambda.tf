data "aws_ecr_authorization_token" "token" {
}

data "aws_caller_identity" "this" {}

resource "random_string" "this" {
  length  = 4
  special = false
  lower   = true
  upper   = false
}

locals {
  source_path                                            = "${path.module}/.."
  health_check_function_name_and_ecr_repo_name           = "${var.environment}-${var.service_underscore}-health_check-${random_string.this.result}"
  validate_input_function_name_and_ecr_repo_name         = "${var.environment}-${var.service_underscore}-validate_input-${random_string.this.result}"
  auto_resume_aurora_function_name_and_ecr_repo_name     = "${var.environment}-${var.service_underscore}-auto_resume_aurora-${random_string.this.result}"
  upsert_run_function_name_and_ecr_repo_name             = "${var.environment}-${var.service_underscore}-upsert_run-${random_string.this.result}"
  create_run_function_name_and_ecr_repo_name             = "${var.environment}-${var.service_underscore}-create_run-${random_string.this.result}"
  create_email_function_name_and_ecr_repo_name           = "${var.environment}-${var.service_underscore}-create_email-${random_string.this.result}"
  send_email_function_name_and_ecr_repo_name             = "${var.environment}-${var.service_underscore}-send_email-${random_string.this.result}"
  list_runs_function_name_and_ecr_repo_name              = "${var.environment}-${var.service_underscore}-list_runs-${random_string.this.result}"
  get_run_function_name_and_ecr_repo_name                = "${var.environment}-${var.service_underscore}-get_run-${random_string.this.result}"
  list_emails_function_name_and_ecr_repo_name            = "${var.environment}-${var.service_underscore}-list_emails-${random_string.this.result}"
  update_run_schedule_function_name_and_ecr_repo_name    = "${var.environment}-${var.service_underscore}-update_run_schedule-${random_string.this.result}"
  dispatch_scheduled_run_function_name_and_ecr_repo_name = "${var.environment}-${var.service_underscore}-dispatch_scheduled_run-${random_string.this.result}"

  bucket_name         = "${var.environment}-${var.bucket_name}"
  private_bucket_name = "${var.environment}-${var.private_bucket_name}"

  # Hash only the build context, including relative paths so renames invalidate the tag.
  image_repositories = {
    health_check           = local.health_check_function_name_and_ecr_repo_name
    validate_input         = local.validate_input_function_name_and_ecr_repo_name
    auto_resume            = local.auto_resume_aurora_function_name_and_ecr_repo_name
    upsert_run             = local.upsert_run_function_name_and_ecr_repo_name
    create_email           = local.create_email_function_name_and_ecr_repo_name
    send_email             = local.send_email_function_name_and_ecr_repo_name
    list_runs              = local.list_runs_function_name_and_ecr_repo_name
    create_run             = local.create_run_function_name_and_ecr_repo_name
    get_run                = local.get_run_function_name_and_ecr_repo_name
    list_emails            = local.list_emails_function_name_and_ecr_repo_name
    update_run_schedule    = local.update_run_schedule_function_name_and_ecr_repo_name
    dispatch_scheduled_run = local.dispatch_scheduled_run_function_name_and_ecr_repo_name
  }
  image_tags = {
    for folder, repo in local.image_repositories : folder => sha256(jsonencode({
      for file in fileset("${local.source_path}/${folder}", "**") :
      file => filesha256("${local.source_path}/${folder}/${file}")
      if !contains(split("/", file), "__pycache__")
    }))
  }
}

# Resolve the pushed tag in ECR after the builds. The Docker provider's resource
# ID can still refer to the previous manifest during a replacement.
data "aws_ecr_image" "deployed" {
  for_each        = local.image_repositories
  repository_name = each.value
  image_tag       = local.image_tags[each.key]

  depends_on = [
    module.health_check_docker_image,
    module.validate_input_docker_image,
    module.auto_resume_aurora_docker_image,
    module.upsert_run_docker_image,
    module.create_email_docker_image,
    module.send_email_docker_image,
    module.list_runs_docker_image,
    module.create_run_docker_image,
    module.get_run_docker_image,
    module.list_emails_docker_image,
    module.update_run_schedule_docker_image,
    module.dispatch_scheduled_run_docker_image,
  ]
}

locals {
  image_uris = {
    for folder, image in data.aws_ecr_image.deployed :
    folder => "${data.aws_caller_identity.this.account_id}.dkr.ecr.${var.aws_region}.amazonaws.com/${image.repository_name}@${image.image_digest}"
  }
}

output "lambda_images" {
  description = "Expected image and source tag for each container Lambda in this deployment."
  value = {
    for folder, repo in local.image_repositories : repo => {
      uri = local.image_uris[folder]
      tag = local.image_tags[folder]
    }
  }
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
# GET /email-service/health #########
####################################
####################################
####################################

module "health_check_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name  = local.health_check_function_name_and_ecr_repo_name
  description    = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: GET /email-service/health"
  create_package = false
  timeout        = 15

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = local.image_uris["health_check"]

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = {
    "ENVIRONMENT"                        = var.environment,
    "SERVICE"                            = var.service_underscore
    "DATABASE_NAME"                      = var.database_name
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
  }

  allowed_triggers = {
    AllowExecutionFromAPIGateway = {
      service    = "apigateway"
      source_arn = "${module.api_gateway.api_execution_arn}/*/*"
    }
  }

  ######################
  # Additional policies
  ######################

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect = "Allow",
      actions = [
        "rds-data:ExecuteStatement",
        "rds-data:BatchExecuteStatement",
        "rds-data:BeginTransaction",
        "rds-data:CommitTransaction",
        "rds-data:RollbackTransaction"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_arn
      ]
    },
    secrets_manager_access = {
      effect = "Allow",
      actions = [
        "secretsmanager:GetSecretValue"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
      ]
    }
  }
}

module "health_check_docker_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = true
  image_tag            = local.image_tags["health_check"]
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.health_check_function_name_and_ecr_repo_name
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

  # docker_file_path = "${local.source_path}/path/to/Dockerfile" # set `docker_file_path` If your Dockerfile is not in `source_path`
  source_path = "${local.source_path}/health_check/" # Remember to change
  triggers = {
    source_hash = local.image_tags["health_check"]
  }

}

####################################
####################################
####################################
# POST /send-email #################
####################################
####################################
####################################

module "validate_input_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name  = local.validate_input_function_name_and_ecr_repo_name                             # Remember to change
  description    = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: POST /send-email" # Remember to change
  create_package = false
  timeout        = 60
  memory_size    = 512

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = local.image_uris["validate_input"] # Remember to change

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = {
    "OPEN_TRACKING_ENABLED"              = tostring(var.enable_open_tracking)
    "ENVIRONMENT"                        = var.environment
    "SERVICE"                            = var.service_underscore
    "BUCKET_NAME"                        = local.bucket_name
    "AUTO_RESUMER_SQS_QUEUE_URL"         = module.auto_resumer_sqs.queue_url
    "UPSERT_RUN_SQS_QUEUE_URL"           = module.upsert_run_sqs.queue_url
    "CREATE_EMAIL_SQS_QUEUE_URL"         = module.create_email_sqs.queue_url
    "DATABASE_NAME"                      = var.database_name
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
  }

  allowed_triggers = {
    AllowExecutionFromAPIGateway = {
      service    = "apigateway"
      source_arn = "${module.api_gateway.api_execution_arn}/*/*"
    }
  }

  tags = {
    "Prewarm" = "true"
  }
  ######################
  # Additional policies
  ######################

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect = "Allow",
      actions = [
        "rds-data:ExecuteStatement",
        "rds-data:BatchExecuteStatement",
        "rds-data:BeginTransaction",
        "rds-data:CommitTransaction",
        "rds-data:RollbackTransaction"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_arn
      ]
    },
    secrets_manager_access = {
      effect = "Allow",
      actions = [
        "secretsmanager:GetSecretValue"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
      ]
    }
    s3_crud = {
      effect = "Allow",
      actions = [
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:CreateBucket",
        "s3:DeleteBucket",
        "s3:PutObject",
        "s3:GetObject",
        "s3:DeleteObject",
        "s3:ListBucketMultipartUploads",
        "s3:ListMultipartUploadParts",
        "s3:AbortMultipartUpload"
      ],
      resources = [
        "arn:aws:s3:::${local.bucket_name}",
        "arn:aws:s3:::${local.bucket_name}/*"
      ]
    },
    sqs_send_message = {
      effect = "Allow",
      actions = [
        "sqs:SendMessage"
      ],
      resources = [
        "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.this.account_id}:${module.auto_resumer_sqs.queue_name}"
      ]
    },
  }
}

module "validate_input_docker_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = true
  image_tag            = local.image_tags["validate_input"]
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.validate_input_function_name_and_ecr_repo_name # Remember to change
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

  # docker_file_path = "${local.source_path}/path/to/Dockerfile" # set `docker_file_path` If your Dockerfile is not in `source_path`
  source_path = "${local.source_path}/validate_input/" # Remember to change
  triggers = {
    source_hash = local.image_tags["validate_input"]
  }

}

module "auto_resume_aurora_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name = local.auto_resume_aurora_function_name_and_ecr_repo_name                                                                       # Remember to change
  description   = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: POST /send-email (auto resume aurora  & forward to upsert_run)" # Remember to change
  event_source_mapping = {
    sqs = {
      event_source_arn        = module.auto_resumer_sqs.queue_arn
      function_response_types = ["ReportBatchItemFailures"] # Setting to ["ReportBatchItemFailures"] means that when the Lambda function processes a batch of SQS messages, it can report which messages failed to process.
      scaling_config = {
        # The `maximum_concurrency` parameter limits the number of concurrent Lambda instances that can process messages from the SQS queue.
        # Setting `maximum_concurrency = 5` means that up to 5 Lambda instances can run simultaneously, each processing different messages from the SQS queue.
        # It ensures that multiple messages can be processed in parallel, increasing throughput, but each message is still processed only once by a single Lambda instance.
        maximum_concurrency = 20
      }
    }
  }
  create_package = false
  timeout        = 60
  memory_size    = 1024

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = local.image_uris["auto_resume"] # Remember to change

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = {
    "ENVIRONMENT"                        = var.environment
    "SERVICE"                            = var.service_underscore
    "BUCKET_NAME"                        = local.bucket_name
    "AUTO_RESUMER_SQS_QUEUE_URL"         = module.auto_resumer_sqs.queue_url
    "UPSERT_RUN_SQS_QUEUE_URL"           = module.upsert_run_sqs.queue_url
    "DATABASE_NAME"                      = var.database_name
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
    "DOMAIN_NAME"                        = var.domain_name
  }

  allowed_triggers = {
    allow_execution_from_sqs = {
      principal  = "sqs.amazonaws.com"
      source_arn = module.auto_resumer_sqs.queue_arn
    }
  }

  tags = {
    "Prewarm" = "true"
  }
  ######################
  # Additional policies
  ######################

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect = "Allow",
      actions = [
        "rds-data:ExecuteStatement",
        "rds-data:BatchExecuteStatement",
        "rds-data:BeginTransaction",
        "rds-data:CommitTransaction",
        "rds-data:RollbackTransaction"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_arn
      ]
    },
    secrets_manager_access = {
      effect = "Allow",
      actions = [
        "secretsmanager:GetSecretValue"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
      ]
    },

    sqs_receive_message = {
      effect = "Allow",
      actions = [
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
        "sqs:GetQueueAttributes"
      ],
      resources = [
        "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.this.account_id}:${module.auto_resumer_sqs.queue_name}",
      ]
    },
    s3_crud = {
      effect = "Allow",
      actions = [
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:CreateBucket",
        "s3:DeleteBucket",
        "s3:PutObject",
        "s3:GetObject",
        "s3:DeleteObject",
        "s3:ListBucketMultipartUploads",
        "s3:ListMultipartUploadParts",
        "s3:AbortMultipartUpload"
      ],
      resources = [
        "arn:aws:s3:::${local.bucket_name}",
        "arn:aws:s3:::${local.bucket_name}/*"
      ]
    },
    sqs_send_message = {
      effect = "Allow",
      actions = [
        "sqs:SendMessage"
      ],
      resources = [
        "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.this.account_id}:${module.upsert_run_sqs.queue_name}"
      ]
    }
  }
}

module "auto_resume_aurora_docker_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = true
  image_tag            = local.image_tags["auto_resume"]
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.auto_resume_aurora_function_name_and_ecr_repo_name # Remember to change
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

  # docker_file_path = "${local.source_path}/path/to/Dockerfile" # set `docker_file_path` If your Dockerfile is not in `source_path`
  source_path = "${local.source_path}/auto_resume/" # Remember to change
  triggers = {
    source_hash = local.image_tags["auto_resume"]
  }

}

module "upsert_run_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name = local.upsert_run_function_name_and_ecr_repo_name                                              # Remember to change
  description   = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: POST /send-email (upsert run)" # Remember to change
  event_source_mapping = {
    sqs = {
      event_source_arn        = module.upsert_run_sqs.queue_arn
      function_response_types = ["ReportBatchItemFailures"] # Setting to ["ReportBatchItemFailures"] means that when the Lambda function processes a batch of SQS messages, it can report which messages failed to process.
      scaling_config = {
        # The `maximum_concurrency` parameter limits the number of concurrent Lambda instances that can process messages from the SQS queue.
        # Setting `maximum_concurrency = 5` means that up to 5 Lambda instances can run simultaneously, each processing different messages from the SQS queue.
        # It ensures that multiple messages can be processed in parallel, increasing throughput, but each message is still processed only once by a single Lambda instance.
        maximum_concurrency = 20
      }
    }
  }
  create_package = false
  timeout        = 600
  memory_size    = 1024

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = local.image_uris["upsert_run"] # Remember to change

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = {
    "ENVIRONMENT"                        = var.environment
    "SERVICE"                            = var.service_underscore
    "BUCKET_NAME"                        = local.bucket_name
    "UPSERT_RUN_SQS_QUEUE_URL"           = module.upsert_run_sqs.queue_url
    "CREATE_EMAIL_SQS_QUEUE_URL"         = module.create_email_sqs.queue_url
    "DOMAIN_NAME"                        = var.domain_name
    "DATABASE_NAME"                      = var.database_name
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
  }

  allowed_triggers = {
    allow_execution_from_sqs = {
      principal  = "sqs.amazonaws.com"
      source_arn = module.upsert_run_sqs.queue_arn
    }
  }

  tags = {
    "Prewarm" = "true"
  }
  ######################
  # Additional policies
  ######################

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect = "Allow",
      actions = [
        "rds-data:ExecuteStatement",
        "rds-data:BatchExecuteStatement",
        "rds-data:BeginTransaction",
        "rds-data:CommitTransaction",
        "rds-data:RollbackTransaction"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_arn
      ]
    },
    secrets_manager_access = {
      effect = "Allow",
      actions = [
        "secretsmanager:GetSecretValue"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
      ]
    },

    sqs_receive_message = {
      effect = "Allow",
      actions = [
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
        "sqs:GetQueueAttributes"
      ],
      resources = [
        "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.this.account_id}:${module.upsert_run_sqs.queue_name}",
      ]
    },
    s3_crud = {
      effect = "Allow",
      actions = [
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:CreateBucket",
        "s3:DeleteBucket",
        "s3:PutObject",
        "s3:GetObject",
        "s3:DeleteObject",
        "s3:ListBucketMultipartUploads",
        "s3:ListMultipartUploadParts",
        "s3:AbortMultipartUpload"
      ],
      resources = [
        "arn:aws:s3:::${local.bucket_name}",
        "arn:aws:s3:::${local.bucket_name}/*"
      ]
    },
    sqs_send_message = {
      effect = "Allow",
      actions = [
        "sqs:SendMessage"
      ],
      resources = [
        "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.this.account_id}:${module.create_email_sqs.queue_name}"
      ]
    }
  }
}

module "upsert_run_docker_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = true
  image_tag            = local.image_tags["upsert_run"]
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.upsert_run_function_name_and_ecr_repo_name # Remember to change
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

  # docker_file_path = "${local.source_path}/path/to/Dockerfile" # set `docker_file_path` If your Dockerfile is not in `source_path`
  source_path = "${local.source_path}/upsert_run/" # Remember to change
  triggers = {
    source_hash = local.image_tags["upsert_run"]
  }

}

module "create_email_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name = local.create_email_function_name_and_ecr_repo_name                                                   # Remember to change
  description   = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: POST /send-email (create email item)" # Remember to change
  event_source_mapping = {
    sqs = {
      event_source_arn        = module.create_email_sqs.queue_arn
      function_response_types = ["ReportBatchItemFailures"] # Setting to ["ReportBatchItemFailures"] means that when the Lambda function processes a batch of SQS messages, it can report which messages failed to process.
      scaling_config = {
        # The `maximum_concurrency` parameter limits the number of concurrent Lambda instances that can process messages from the SQS queue.
        # Setting `maximum_concurrency = 5` means that up to 5 Lambda instances can run simultaneously, each processing different messages from the SQS queue.
        # It ensures that multiple messages can be processed in parallel, increasing throughput, but each message is still processed only once by a single Lambda instance.
        maximum_concurrency = 20
      }
    }
  }
  create_package = false
  timeout        = 600
  memory_size    = 1024

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = local.image_uris["create_email"] # Remember to change

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = {
    "ENVIRONMENT"                        = var.environment
    "SERVICE"                            = var.service_underscore
    "BUCKET_NAME"                        = local.bucket_name
    "CREATE_EMAIL_SQS_QUEUE_URL"         = module.create_email_sqs.queue_url
    "SEND_EMAIL_SQS_QUEUE_URL"           = module.send_email_sqs.queue_url
    "DATABASE_NAME"                      = var.database_name
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
    "JWT_SECRET"                         = data.aws_secretsmanager_secret_version.jwt_secret.secret_string
    "SCHEDULE_GROUP_NAME"                = aws_scheduler_schedule_group.scheduled_email.name
    "SCHEDULER_ROLE_ARN"                 = aws_iam_role.dispatch_scheduled_run_scheduler_role.arn
    "DISPATCH_SCHEDULED_RUN_LAMBDA_ARN"  = module.dispatch_scheduled_run_lambda.lambda_function_arn
    "SCHEDULED_RUN_DLQ_ARN"              = module.scheduled_run_dlq.queue_arn
  }

  allowed_triggers = {
    allow_execution_from_sqs = {
      principal  = "sqs.amazonaws.com"
      source_arn = module.send_email_sqs.queue_arn
    }
  }

  tags = {
    "Prewarm" = "true"
  }
  ######################
  # Additional policies
  ######################

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect = "Allow",
      actions = [
        "rds-data:ExecuteStatement",
        "rds-data:BatchExecuteStatement",
        "rds-data:BeginTransaction",
        "rds-data:CommitTransaction",
        "rds-data:RollbackTransaction"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_arn
      ]
    },
    secrets_manager_access = {
      effect = "Allow",
      actions = [
        "secretsmanager:GetSecretValue"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"],
        data.aws_secretsmanager_secret.jwt_secret.arn
      ]
    },

    sqs_receive_message = {
      effect = "Allow",
      actions = [
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
        "sqs:GetQueueAttributes"
      ],
      resources = [
        "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.this.account_id}:${module.create_email_sqs.queue_name}"
      ]
    },
    s3_crud = {
      effect = "Allow",
      actions = [
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:CreateBucket",
        "s3:DeleteBucket",
        "s3:PutObject",
        "s3:GetObject",
        "s3:DeleteObject",
        "s3:ListBucketMultipartUploads",
        "s3:ListMultipartUploadParts",
        "s3:AbortMultipartUpload"
      ],
      resources = [
        "arn:aws:s3:::${local.bucket_name}",
        "arn:aws:s3:::${local.bucket_name}/*"
      ]
    },
    sqs_send_message = {
      effect = "Allow",
      actions = [
        "sqs:SendMessage"
      ],
      resources = [
        "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.this.account_id}:${module.send_email_sqs.queue_name}"
      ]
    },
    scheduler_create_schedule = {
      effect = "Allow",
      actions = [
        "scheduler:CreateSchedule"
      ],
      resources = [
        "arn:aws:scheduler:${var.aws_region}:${data.aws_caller_identity.this.account_id}:schedule/${aws_scheduler_schedule_group.scheduled_email.name}/*"
      ]
    },
    scheduler_pass_role = {
      effect = "Allow",
      actions = [
        "iam:PassRole"
      ],
      resources = [
        aws_iam_role.dispatch_scheduled_run_scheduler_role.arn
      ],
      condition = {
        stringequals_condition = {
          test     = "StringEquals"
          variable = "iam:PassedToService"
          values   = ["scheduler.amazonaws.com"]
        }
      }
    }
  }
}

module "create_email_docker_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = true
  image_tag            = local.image_tags["create_email"]
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.create_email_function_name_and_ecr_repo_name # Remember to change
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

  # docker_file_path = "${local.source_path}/path/to/Dockerfile" # set `docker_file_path` If your Dockerfile is not in `source_path`
  source_path = "${local.source_path}/create_email/" # Remember to change
  triggers = {
    source_hash = local.image_tags["create_email"]
  }

}

module "send_email_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name = local.send_email_function_name_and_ecr_repo_name
  description   = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: POST /send-email"
  event_source_mapping = {
    sqs = {
      event_source_arn        = module.send_email_sqs.queue_arn
      function_response_types = ["ReportBatchItemFailures"] # Setting to ["ReportBatchItemFailures"] means that when the Lambda function processes a batch of SQS messages, it can report which messages failed to process.
      scaling_config = {
        # The `maximum_concurrency` parameter limits the number of concurrent Lambda instances that can process messages from the SQS queue.
        # Setting `maximum_concurrency = 5` means that up to 5 Lambda instances can run simultaneously, each processing different messages from the SQS queue.
        # It ensures that multiple messages can be processed in parallel, increasing throughput, but each message is still processed only once by a single Lambda instance.
        maximum_concurrency = 10
      }
    }
  }
  create_package = false
  timeout        = 600
  memory_size    = 1024

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = local.image_uris["send_email"]

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = {
    "SES_TRACKING_CONFIGURATION_SET"     = var.enable_open_tracking && local.tracking_configured ? aws_sesv2_configuration_set_event_destination.tracking[0].configuration_set_name : ""
    "OPEN_TRACKING_RETENTION_DAYS"       = tostring(var.open_tracking_retention_days)
    "ENVIRONMENT"                        = var.environment,
    "SERVICE"                            = var.service_underscore,
    "DOMAIN_NAME"                        = var.domain_name,
    "BUCKET_NAME"                        = local.bucket_name,
    "PRIVATE_BUCKET_NAME"                = local.private_bucket_name,
    "SEND_EMAIL_SQS_QUEUE_URL"           = module.send_email_sqs.queue_url
    "DATABASE_NAME"                      = var.database_name,
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn,
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
  }

  allowed_triggers = {
    allow_execution_from_sqs = {
      principal  = "sqs.amazonaws.com"
      source_arn = module.send_email_sqs.queue_arn
    }
  }

  tags = {
    "Prewarm" = "true"
  }
  ######################
  # Additional policies
  ######################

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect = "Allow",
      actions = [
        "rds-data:ExecuteStatement",
        "rds-data:BatchExecuteStatement",
        "rds-data:BeginTransaction",
        "rds-data:CommitTransaction",
        "rds-data:RollbackTransaction"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_arn
      ]
    },
    secrets_manager_access = {
      effect = "Allow",
      actions = [
        "secretsmanager:GetSecretValue"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
      ]
    },

    ses_send_email = {
      effect = "Allow",
      actions = [
        "ses:SendEmail",
        "ses:SendRawEmail"
      ],
      resources = concat([
        "arn:aws:ses:ap-northeast-1:${data.aws_caller_identity.this.account_id}:identity/awseducate.cloudambassador@gmail.com",
        "arn:aws:ses:ap-northeast-1:${data.aws_caller_identity.this.account_id}:identity/aws-educate.tw"
      ], var.enable_open_tracking ? aws_sesv2_configuration_set.tracking[*].arn : [])
    },
    sender_queue = {
      effect = "Allow"
      actions = concat([
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
        "sqs:GetQueueAttributes"
      ], var.enable_open_tracking ? ["sqs:SendMessage"] : [])
      resources = [module.send_email_sqs.queue_arn]
    },
    s3_crud = {
      effect = "Allow",
      actions = [
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:CreateBucket",
        "s3:DeleteBucket",
        "s3:PutObject",
        "s3:GetObject",
        "s3:DeleteObject",
        "s3:ListBucketMultipartUploads",
        "s3:ListMultipartUploadParts",
        "s3:AbortMultipartUpload"
      ],
      resources = [
        "arn:aws:s3:::${local.bucket_name}",
        "arn:aws:s3:::${local.bucket_name}/*",
        "arn:aws:s3:::${local.private_bucket_name}",
        "arn:aws:s3:::${local.private_bucket_name}/*"
      ]
    }
  }
}

module "send_email_docker_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = true
  image_tag            = local.image_tags["send_email"]
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.send_email_function_name_and_ecr_repo_name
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

  # docker_file_path = "${local.source_path}/path/to/Dockerfile" # set `docker_file_path` If your Dockerfile is not in `source_path`
  source_path = "${local.source_path}/send_email/" # Remember to change
  triggers = {
    source_hash = local.image_tags["send_email"]
  }

}


####################################
####################################
####################################
# GET /runs #######################
####################################
####################################
####################################

module "list_runs_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name  = local.list_runs_function_name_and_ecr_repo_name                           # Remember to change
  description    = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: GET /runs" # Remember to change
  create_package = false
  timeout        = 30

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = local.image_uris["list_runs"] # Remember to change

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = {
    "ENVIRONMENT"                        = var.environment
    "SERVICE"                            = var.service_underscore
    "BUCKET_NAME"                        = local.bucket_name
    "DATABASE_NAME"                      = var.database_name
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
    "AUTO_RESUME_AURORA_LAMBDA_NAME"     = local.auto_resume_aurora_function_name_and_ecr_repo_name
  }

  allowed_triggers = {
    AllowExecutionFromAPIGateway = {
      service    = "apigateway"
      source_arn = "${module.api_gateway.api_execution_arn}/*/*"
    }
  }

  tags = {
    "Prewarm" = "true"
  }
  ######################
  # Additional policies
  ######################

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect = "Allow",
      actions = [
        "rds-data:ExecuteStatement",
        "rds-data:BatchExecuteStatement",
        "rds-data:BeginTransaction",
        "rds-data:CommitTransaction",
        "rds-data:RollbackTransaction"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_arn
      ]
    },
    secrets_manager_access = {
      effect = "Allow",
      actions = [
        "secretsmanager:GetSecretValue"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
      ]
    },

    s3_crud = {
      effect = "Allow",
      actions = [
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:CreateBucket",
        "s3:DeleteBucket",
        "s3:PutObject",
        "s3:GetObject",
        "s3:DeleteObject",
        "s3:ListBucketMultipartUploads",
        "s3:ListMultipartUploadParts",
        "s3:AbortMultipartUpload"
      ],
      resources = [
        "arn:aws:s3:::${local.bucket_name}",
        "arn:aws:s3:::${local.bucket_name}/*"
      ]
    },
    lambda_invoke = {
      effect = "Allow",
      actions = [
        "lambda:InvokeFunction"
      ],
      resources = [
        "arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.this.account_id}:function:${local.auto_resume_aurora_function_name_and_ecr_repo_name}"
      ]
    }
  }
}

module "list_runs_docker_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = true
  image_tag            = local.image_tags["list_runs"]
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.list_runs_function_name_and_ecr_repo_name # Remember to change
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

  # docker_file_path = "${local.source_path}/path/to/Dockerfile" # set `docker_file_path` If your Dockerfile is not in `source_path`
  source_path = "${local.source_path}/list_runs/" # Remember to change
  triggers = {
    source_hash = local.image_tags["list_runs"]
  }

}

####################################
####################################
####################################
# POST /runs ########################
####################################
####################################
####################################

module "create_run_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name  = local.create_run_function_name_and_ecr_repo_name                           # Remember to change
  description    = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: POST /runs" # Remember to change
  create_package = false
  timeout        = 60
  memory_size    = 512

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = local.image_uris["create_run"] # Remember to change

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = {
    "ENVIRONMENT"                        = var.environment
    "SERVICE"                            = var.service_underscore
    "BUCKET_NAME"                        = local.bucket_name
    "CREATE_EMAIL_SQS_QUEUE_URL"         = module.create_email_sqs.queue_url
    "DATABASE_NAME"                      = var.database_name
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
    "DOMAIN_NAME"                        = var.domain_name
    "AUTO_RESUME_AURORA_LAMBDA_NAME"     = local.auto_resume_aurora_function_name_and_ecr_repo_name
  }

  allowed_triggers = {
    AllowExecutionFromAPIGateway = {
      service    = "apigateway"
      source_arn = "${module.api_gateway.api_execution_arn}/*/*"
    }
  }

  tags = {
    "Prewarm" = "true"
  }
  ######################
  # Additional policies
  ######################

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect = "Allow",
      actions = [
        "rds-data:ExecuteStatement",
        "rds-data:BatchExecuteStatement",
        "rds-data:BeginTransaction",
        "rds-data:CommitTransaction",
        "rds-data:RollbackTransaction"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_arn
      ]
    },
    secrets_manager_access = {
      effect = "Allow",
      actions = [
        "secretsmanager:GetSecretValue"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
      ]
    }
    s3_crud = {
      effect = "Allow",
      actions = [
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:CreateBucket",
        "s3:DeleteBucket",
        "s3:PutObject",
        "s3:GetObject",
        "s3:DeleteObject",
        "s3:ListBucketMultipartUploads",
        "s3:ListMultipartUploadParts",
        "s3:AbortMultipartUpload"
      ],
      resources = [
        "arn:aws:s3:::${local.bucket_name}",
        "arn:aws:s3:::${local.bucket_name}/*"
      ]
    },
    sqs_send_message = {
      effect = "Allow",
      actions = [
        "sqs:SendMessage"
      ],
      resources = [
        "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.this.account_id}:${module.create_email_sqs.queue_name}"
      ]
    },
    lambda_invoke = {
      effect = "Allow",
      actions = [
        "lambda:InvokeFunction"
      ],
      resources = [
        "arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.this.account_id}:function:${local.auto_resume_aurora_function_name_and_ecr_repo_name}"
      ]
    },
  }
}

module "create_run_docker_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = true
  image_tag            = local.image_tags["create_run"]
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.create_run_function_name_and_ecr_repo_name # Remember to change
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

  # docker_file_path = "${local.source_path}/path/to/Dockerfile" # set `docker_file_path` If your Dockerfile is not in `source_path`
  source_path = "${local.source_path}/create_run/" # Remember to change
  triggers = {
    source_hash = local.image_tags["create_run"]
  }

}

####################################
####################################
####################################
# GET /runs/{run_id} ###############
####################################
####################################
####################################

module "get_run_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name  = local.get_run_function_name_and_ecr_repo_name                                      # Remember to change
  description    = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: GET /runs/{run_id}" # Remember to change
  create_package = false
  timeout        = 30

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = local.image_uris["get_run"] # Remember to change

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = {
    "ENVIRONMENT"                        = var.environment
    "SERVICE"                            = var.service_underscore
    "BUCKET_NAME"                        = local.bucket_name
    "DATABASE_NAME"                      = var.database_name
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
    "AUTO_RESUME_AURORA_LAMBDA_NAME"     = local.auto_resume_aurora_function_name_and_ecr_repo_name
  }

  allowed_triggers = {
    AllowExecutionFromAPIGateway = {
      service    = "apigateway"
      source_arn = "${module.api_gateway.api_execution_arn}/*/*"
    }
  }

  tags = {
    "Prewarm" = "true"
  }
  ######################
  # Additional policies
  ######################

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect = "Allow",
      actions = [
        "rds-data:ExecuteStatement",
        "rds-data:BatchExecuteStatement",
        "rds-data:BeginTransaction",
        "rds-data:CommitTransaction",
        "rds-data:RollbackTransaction"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_arn
      ]
    },
    secrets_manager_access = {
      effect = "Allow",
      actions = [
        "secretsmanager:GetSecretValue"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
      ]
    },

    s3_crud = {
      effect = "Allow",
      actions = [
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:CreateBucket",
        "s3:DeleteBucket",
        "s3:PutObject",
        "s3:GetObject",
        "s3:DeleteObject",
        "s3:ListBucketMultipartUploads",
        "s3:ListMultipartUploadParts",
        "s3:AbortMultipartUpload"
      ],
      resources = [
        "arn:aws:s3:::${local.bucket_name}",
        "arn:aws:s3:::${local.bucket_name}/*"
      ]
    },
    lambda_invoke = {
      effect = "Allow",
      actions = [
        "lambda:InvokeFunction"
      ],
      resources = [
        "arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.this.account_id}:function:${local.auto_resume_aurora_function_name_and_ecr_repo_name}"
      ]
    }
  }
}

module "get_run_docker_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = true
  image_tag            = local.image_tags["get_run"]
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.get_run_function_name_and_ecr_repo_name # Remember to change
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

  # docker_file_path = "${local.source_path}/path/to/Dockerfile" # set `docker_file_path` If your Dockerfile is not in `source_path`
  source_path = "${local.source_path}/get_run/" # Remember to change
  triggers = {
    source_hash = local.image_tags["get_run"]
  }

}



####################################
####################################
####################################
# GET /runs/{run_id}/emails ########
####################################
####################################
####################################

module "list_emails_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name  = local.list_emails_function_name_and_ecr_repo_name                                         # Remember to change
  description    = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: GET /runs/{run_id}/emails" # Remember to change
  create_package = false
  timeout        = 30

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = local.image_uris["list_emails"] # Remember to change

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = {
    "ENVIRONMENT"                        = var.environment
    "SERVICE"                            = var.service_underscore
    "BUCKET_NAME"                        = local.bucket_name
    "DATABASE_NAME"                      = var.database_name
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
    "AUTO_RESUME_AURORA_LAMBDA_NAME"     = local.auto_resume_aurora_function_name_and_ecr_repo_name
  }

  allowed_triggers = {
    AllowExecutionFromAPIGateway = {
      service    = "apigateway"
      source_arn = "${module.api_gateway.api_execution_arn}/*/*"
    }
  }

  tags = {
    "Prewarm" = "true"
  }
  ######################
  # Additional policies
  ######################

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect = "Allow",
      actions = [
        "rds-data:ExecuteStatement",
        "rds-data:BatchExecuteStatement",
        "rds-data:BeginTransaction",
        "rds-data:CommitTransaction",
        "rds-data:RollbackTransaction"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_arn
      ]
    },
    secrets_manager_access = {
      effect = "Allow",
      actions = [
        "secretsmanager:GetSecretValue"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
      ]
    },
    s3_crud = {
      effect = "Allow",
      actions = [
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:CreateBucket",
        "s3:DeleteBucket",
        "s3:PutObject",
        "s3:GetObject",
        "s3:DeleteObject",
        "s3:ListBucketMultipartUploads",
        "s3:ListMultipartUploadParts",
        "s3:AbortMultipartUpload"
      ],
      resources = [
        "arn:aws:s3:::${local.bucket_name}",
        "arn:aws:s3:::${local.bucket_name}/*"
      ]
    },
    lambda_invoke = {
      effect = "Allow",
      actions = [
        "lambda:InvokeFunction"
      ],
      resources = [
        "arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.this.account_id}:function:${local.auto_resume_aurora_function_name_and_ecr_repo_name}"
      ]
    }
  }
}

module "list_emails_docker_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = true
  image_tag            = local.image_tags["list_emails"]
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.list_emails_function_name_and_ecr_repo_name # Remember to change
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

  # docker_file_path = "${local.source_path}/path/to/Dockerfile" # set `docker_file_path` If your Dockerfile is not in `source_path`
  source_path = "${local.source_path}/list_emails/" # Remember to change
  triggers = {
    source_hash = local.image_tags["list_emails"]
  }

}

####################################
####################################
####################################
# PATCH /runs/{run_id}/schedule ####
####################################
####################################
####################################

module "update_run_schedule_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name  = local.update_run_schedule_function_name_and_ecr_repo_name                                     # Remember to change
  description    = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: PATCH /runs/{run_id}/schedule" # Remember to change
  create_package = false
  timeout        = 60
  memory_size    = 512

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = local.image_uris["update_run_schedule"] # Remember to change

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = {
    "ENVIRONMENT"                        = var.environment
    "SERVICE"                            = var.service_underscore
    "DATABASE_NAME"                      = var.database_name
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
    "AUTO_RESUME_AURORA_LAMBDA_NAME"     = local.auto_resume_aurora_function_name_and_ecr_repo_name
    "DISPATCH_SCHEDULED_RUN_LAMBDA_NAME" = local.dispatch_scheduled_run_function_name_and_ecr_repo_name
    "SCHEDULE_GROUP_NAME"                = aws_scheduler_schedule_group.scheduled_email.name
  }

  allowed_triggers = {
    AllowExecutionFromAPIGateway = {
      service    = "apigateway"
      source_arn = "${module.api_gateway.api_execution_arn}/*/*"
    }
  }

  tags = {
    "Prewarm" = "true"
  }
  ######################
  # Additional policies
  ######################

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect = "Allow",
      actions = [
        "rds-data:ExecuteStatement",
        "rds-data:BatchExecuteStatement",
        "rds-data:BeginTransaction",
        "rds-data:CommitTransaction",
        "rds-data:RollbackTransaction"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_arn
      ]
    },
    secrets_manager_access = {
      effect = "Allow",
      actions = [
        "secretsmanager:GetSecretValue"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
      ]
    },
    scheduler_manage_schedule = {
      effect = "Allow",
      actions = [
        "scheduler:GetSchedule",
        "scheduler:UpdateSchedule",
        "scheduler:DeleteSchedule"
      ],
      resources = [
        "arn:aws:scheduler:${var.aws_region}:${data.aws_caller_identity.this.account_id}:schedule/${aws_scheduler_schedule_group.scheduled_email.name}/*"
      ]
    },
    scheduler_pass_role = {
      effect = "Allow",
      actions = [
        "iam:PassRole"
      ],
      resources = [
        aws_iam_role.dispatch_scheduled_run_scheduler_role.arn
      ],
      condition = {
        stringequals_condition = {
          test     = "StringEquals"
          variable = "iam:PassedToService"
          values   = ["scheduler.amazonaws.com"]
        }
      }
    },
    lambda_invoke = {
      effect = "Allow",
      actions = [
        "lambda:InvokeFunction"
      ],
      resources = [
        "arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.this.account_id}:function:${local.auto_resume_aurora_function_name_and_ecr_repo_name}",
        "arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.this.account_id}:function:${local.dispatch_scheduled_run_function_name_and_ecr_repo_name}"
      ]
    }
  }
}

module "update_run_schedule_docker_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = true
  image_tag            = local.image_tags["update_run_schedule"]
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.update_run_schedule_function_name_and_ecr_repo_name # Remember to change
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

  # docker_file_path = "${local.source_path}/path/to/Dockerfile" # set `docker_file_path` If your Dockerfile is not in `source_path`
  source_path = "${local.source_path}/update_run_schedule/" # Remember to change
  triggers = {
    source_hash = local.image_tags["update_run_schedule"]
  }

}

#################################################
#################################################
#################################################
# EventBridge Scheduler Invoke scheduled run ####
#################################################
#################################################
#################################################

module "dispatch_scheduled_run_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"

  function_name  = local.dispatch_scheduled_run_function_name_and_ecr_repo_name                                                          # Remember to change
  description    = "AWS Educate TPET ${var.service_hyphen} in ${var.environment}: EventBridge Scheduler Invoke (dispatch scheduled run)" # Remember to change
  create_package = false
  timeout        = 600
  memory_size    = 1024

  ##################
  # Container Image
  ##################
  package_type  = "Image"
  architectures = [var.lambda_architecture]
  image_uri     = local.image_uris["dispatch_scheduled_run"] # Remember to change

  publish = true # Whether to publish creation/change as new Lambda Function Version.


  environment_variables = {
    "ENVIRONMENT"                        = var.environment
    "SERVICE"                            = var.service_underscore
    "SEND_EMAIL_SQS_QUEUE_URL"           = module.send_email_sqs.queue_url
    "DATABASE_NAME"                      = var.database_name
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
    "AUTO_RESUME_AURORA_LAMBDA_NAME"     = local.auto_resume_aurora_function_name_and_ecr_repo_name
  }

  allowed_triggers = {
    AllowExecutionFromEventBridgeScheduler = {
      service    = "scheduler"
      source_arn = "arn:aws:scheduler:${var.aws_region}:${data.aws_caller_identity.this.account_id}:schedule/${aws_scheduler_schedule_group.scheduled_email.name}/*"
    }
  }

  ###################
  # Async invocation
  ###################
  # EventBridge Scheduler and update_run_schedule invoke this function asynchronously,
  # so errors raised by the function are retried by Lambda instead of the schedule's retry policy
  # Events that still fail after the retries are sent to the scheduled run DLQ
  create_async_event_config    = true
  maximum_retry_attempts       = 2
  maximum_event_age_in_seconds = 1800 # Stop retrying after 30 minutes so a scheduled run is never sent too late
  destination_on_failure       = module.scheduled_run_dlq.queue_arn
  attach_async_event_policy    = true

  tags = {
    "Prewarm" = "true"
  }
  ######################
  # Additional policies
  ######################

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect = "Allow",
      actions = [
        "rds-data:ExecuteStatement",
        "rds-data:BatchExecuteStatement",
        "rds-data:BeginTransaction",
        "rds-data:CommitTransaction",
        "rds-data:RollbackTransaction"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_arn
      ]
    },
    secrets_manager_access = {
      effect = "Allow",
      actions = [
        "secretsmanager:GetSecretValue"
      ],
      resources = [
        module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
      ]
    },
    sqs_send_message = {
      effect = "Allow",
      actions = [
        "sqs:SendMessage"
      ],
      resources = [
        "arn:aws:sqs:${var.aws_region}:${data.aws_caller_identity.this.account_id}:${module.send_email_sqs.queue_name}"
      ]
    },
    lambda_invoke = {
      effect = "Allow",
      actions = [
        "lambda:InvokeFunction"
      ],
      resources = [
        "arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.this.account_id}:function:${local.auto_resume_aurora_function_name_and_ecr_repo_name}"
      ]
    }
  }
}

module "dispatch_scheduled_run_docker_image" {
  source  = "terraform-aws-modules/lambda/aws//modules/docker-build"
  version = "7.7.0"

  create_ecr_repo      = true
  keep_remotely        = true
  use_image_tag        = true
  image_tag            = local.image_tags["dispatch_scheduled_run"]
  image_tag_mutability = "MUTABLE"
  ecr_repo             = local.dispatch_scheduled_run_function_name_and_ecr_repo_name # Remember to change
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

  # docker_file_path = "${local.source_path}/path/to/Dockerfile" # set `docker_file_path` If your Dockerfile is not in `source_path`
  source_path = "${local.source_path}/dispatch_scheduled_run/" # Remember to change
  triggers = {
    source_hash = local.image_tags["dispatch_scheduled_run"]
  }

}

# This handler uses only the Python standard library and the runtime AWS SDK.
module "email_tracking_lambda" {
  source  = "terraform-aws-modules/lambda/aws"
  version = "7.7.0"
  count   = local.tracking_configured ? 1 : 0

  function_name = local.tracking_name
  description   = "Record SES events and expire TPET email tracking data"
  runtime       = "python3.12"
  handler       = "lambda_function.lambda_handler"
  architectures = [var.lambda_architecture]
  timeout       = 60
  artifacts_dir = "${path.module}/.terraform/email_tracking"
  source_path = [{
    path     = "${local.source_path}/email_tracking"
    patterns = ["!.*", ".*\\.py"]
  }]

  environment_variables = {
    "DATABASE_NAME"                      = var.database_name
    "RDS_CLUSTER_ARN"                    = module.aurora_postgresql_v2.cluster_arn
    "RDS_CLUSTER_MASTER_USER_SECRET_ARN" = module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]
    "TRACKING_TOPIC_ARN"                 = aws_sns_topic.tracking[0].arn
  }

  create_current_version_allowed_triggers = false
  allowed_triggers = {
    tracking_notifications = {
      principal  = "sns.amazonaws.com"
      source_arn = aws_sns_topic.tracking[0].arn
    }
    expire_tracking = {
      principal  = "events.amazonaws.com"
      source_arn = aws_cloudwatch_event_rule.expire_tracking[0].arn
    }
  }

  attach_policy_statements = true
  policy_statements = {
    rds_data_access = {
      effect    = "Allow"
      actions   = ["rds-data:ExecuteStatement"]
      resources = [module.aurora_postgresql_v2.cluster_arn]
    }
    secrets_manager_access = {
      effect    = "Allow"
      actions   = ["secretsmanager:GetSecretValue"]
      resources = [module.aurora_postgresql_v2.cluster_master_user_secret[0]["secret_arn"]]
    }
  }
}
