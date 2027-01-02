from unittest.mock import patch

import pytest

from src.email_service.terraform.verify_images import verify

NAME = "preview-email_service-send_email-test"
DIGEST = "sha256:" + "a" * 64
URI = f"registry/{NAME}@{DIGEST}"
IMAGES = {NAME: {"tag": "b" * 64, "uri": URI}}


@pytest.mark.parametrize(
    ("digest", "live", "update", "error"),
    [
        (DIGEST, URI, "Successful", None),
        ("sha256:" + "c" * 64, URI, "Successful", "ECR tag"),
        (None, URI, "Successful", "ECR tag"),
        (DIGEST, URI[:-1] + "d", "Successful", "expected"),
        (DIGEST, URI, "Failed", "expected"),
    ],
)
def test_verify_images(digest, live, update, error):
    responses = [IMAGES, digest, [live, "Active", update]]
    with patch(
        "src.email_service.terraform.verify_images.read_json", side_effect=responses
    ):
        if error:
            with pytest.raises(RuntimeError, match=error):
                verify("preview")
        else:
            verify("preview")


@pytest.mark.parametrize(
    "manifest", [{}, {NAME.replace("preview", "dev"): IMAGES[NAME]}]
)
def test_missing_or_wrong_environment(manifest):
    with patch(
        "src.email_service.terraform.verify_images.read_json", return_value=manifest
    ):
        with pytest.raises(ValueError):
            verify("preview")
