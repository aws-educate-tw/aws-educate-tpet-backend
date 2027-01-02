"""Build a reproducible runtime-only Lambda archive without local dependencies."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

here = Path(__file__).resolve().parent
source = here.parents[2] / "src/email_login"
with ZipFile(here / "lambda_function.zip", "w") as archive:
    for name in ("api.py", "shared.py", "trigger.py"):
        archive.writestr(ZipInfo(name), (source / name).read_bytes(), ZIP_DEFLATED)
    limiter = source.parent / "login_rate_limit.py"
    archive.writestr(ZipInfo(limiter.name), limiter.read_bytes(), ZIP_DEFLATED)
