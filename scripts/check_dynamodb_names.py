"""Check physical DynamoDB table names in tracked Terraform sources."""

import re
import subprocess
from pathlib import Path

import hcl2

ROOT = Path(__file__).resolve().parents[1]
SNAKE_CASE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")
PREFIX = re.compile(
    r"(?:local|dev|development|preview|stage|staging|prod|production|global|tpet)(?:_|$)"
)

# Infrastructure tables have separate conventions. Match the full declaration.
EXCEPTIONS = {
    (
        "terraform/alert_system/dynamodb.tf",
        "alarm_slack_mapping",
    ): "${var.environment}-alarm-slack-mapping",
    ("terraform/backend_setting/dynamodb.tf", "state_locks"): "terraform-locks",
}


def violations(path: str, source: str):
    for block in hcl2.loads(source).get("resource", []):
        for label, table in block.get("aws_dynamodb_table", {}).items():
            name = table.get("name")
            if isinstance(name, str):
                if name == EXCEPTIONS.get((path, label)):
                    continue
                if SNAKE_CASE.fullmatch(name) and not PREFIX.match(name):
                    continue
            yield (
                f"{path}: aws_dynamodb_table.{label} must use a literal lowercase "
                "snake_case name without an environment or tpet prefix "
                "(for example, email_login_challenge)."
            )


def main() -> int:
    files = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "*.tf"], cwd=ROOT, text=True
    )
    failed = False
    for path in files.split("\0"):
        if not path:
            continue
        source = (ROOT / path).read_text(encoding="utf-8")
        if "aws_dynamodb_table" not in source:
            continue
        for message in violations(path, source):
            print(message)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
