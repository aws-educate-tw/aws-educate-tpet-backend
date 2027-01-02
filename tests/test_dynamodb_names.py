import pytest

from scripts.check_dynamodb_names import violations

PATH = "terraform/cognito/email_login/dynamodb.tf"


@pytest.mark.parametrize(
    "name",
    [
        '"dev-tpet-email-login"',
        '"dev_email_login"',
        '"preview_email_login"',
        '"prod_email_login"',
        '"production_email_login"',
        '"staging_email_login"',
        '"development_email_login"',
        '"local_dev_email_login"',
        '"global_email_login"',
        '"tpet_login"',
        '"EmailLogin"',
        '"email__login"',
        '"email_login_"',
        '"${var.environment}_login"',
        "local.name",
    ],
)
def test_rejects_invalid_or_unresolved_physical_names(name):
    source = f'resource "aws_dynamodb_table" "challenge" {{ name = {name} }}'
    (message,) = violations(PATH, source)
    assert PATH in message and "aws_dynamodb_table.challenge" in message


def test_checks_each_table_name_only():
    source = """
    resource "aws_dynamodb_table" "challenge" {
      name = "email_login_challenge"
      attribute { name = "not-a-table" }
    }
    resource "aws_dynamodb_table" "people" { name = "user" }
    resource "aws_dynamodb_table" "missing" { hash_key = "pk" }
    resource "aws_lambda_function" "api" { name = "dev-tpet-email-login" }
    """
    (message,) = violations(PATH, source)
    assert "aws_dynamodb_table.missing" in message


@pytest.mark.parametrize(
    "path, label, name",
    [
        (
            "terraform/alert_system/dynamodb.tf",
            "alarm_slack_mapping",
            "${var.environment}-alarm-slack-mapping",
        ),
        ("terraform/backend_setting/dynamodb.tf", "state_locks", "terraform-locks"),
    ],
)
def test_only_the_existing_infrastructure_tables_are_exempt(path, label, name):
    source = f'resource "aws_dynamodb_table" "{label}" {{ name = "{name}" }}'
    assert not list(violations(path, source))
    assert list(violations(PATH, source))
    assert list(violations(path, source.replace(label, "other")))
    assert list(violations(path, source.replace(name, "other-table")))
