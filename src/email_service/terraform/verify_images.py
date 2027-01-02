"""Check the applied manifest, ECR tags and live Lambda digests before smoke tests."""

import json
import re
import subprocess
import sys


def read_json(*command):
    return json.loads(subprocess.check_output(command, text=True))


def verify(environment):
    images = read_json("terraform", "output", "-json", "lambda_images")
    if not images or not any("-send_email-" in name for name in images):
        raise ValueError("Missing Email Service image manifest or sender")

    for name, image in sorted(images.items()):
        tag, uri = image["tag"], image["uri"]
        if not name.startswith(f"{environment}-email_service-") or not re.fullmatch(
            r"[0-9a-f]{64}", tag
        ):
            raise ValueError(f"Unexpected function or source tag: {name}")

        digest = read_json(
            "aws",
            "ecr",
            "describe-images",
            "--repository-name",
            name,
            "--image-ids",
            f"imageTag={tag}",
            "--query",
            "imageDetails[0].imageDigest",
            "--output",
            "json",
        )
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest or "") or not uri.endswith(
            f"/{name}@{digest}"
        ):
            raise RuntimeError(f"{name}: ECR tag does not match Terraform")

        resolved, state, update = read_json(
            "aws",
            "lambda",
            "get-function",
            "--function-name",
            name,
            "--query",
            "[Code.ResolvedImageUri,Configuration.State,Configuration.LastUpdateStatus]",
            "--output",
            "json",
        )
        if (resolved, state, update) != (uri, "Active", "Successful"):
            raise RuntimeError(
                f"{name}: expected {uri}, got {resolved} ({state}, {update})"
            )
        print(f"Verified {name} {digest}", flush=True)


if __name__ == "__main__":
    verify(sys.argv[1])
