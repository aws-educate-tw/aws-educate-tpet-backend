# Dev password regression for SCRUM-800

Use this manual check with the team's dedicated, disposable dev user. The script checks the AWS account and the original dev password client in us-east-1. It never creates or deletes a user. First login completes a real password change for the fixture.

Use the backend Python environment with boto3 and a dev AWS profile. Prepare a private JSON file outside the repository, owned by the current user with permissions 0600. It must contain `account` (a fixture named `scrum800-test-` followed by hexadecimal digits) and `password` (the permanent test password). Include `temporary_password` when using `--first-login`. Never pass passwords on the command line.

Run from the backend repository root in an interactive terminal before deployment.

```sh
python -u tests/email_login_regression/check.py --credentials "$FIXTURE_FILE" --cognito-only --first-login
```

Omit `--first-login` for an existing confirmed test fixture. Each complete pass checks a valid login, one deliberate incorrect password, a successful retry and the same Cognito identity via GetUser. The script keeps the original token in memory. Use a fresh fixture to repeat first login after deployment.

- Enter `after` once the dev update completes. This rechecks the original access token, repeats the sequence and compares the identity with the baseline.
- Enter `password` for a positive login check during each email failure or feature-disable scenario.
- Enter `quit` to release the in-memory session. Clean up the private fixture file and disposable account through the authorized test workflow.

SDK results cover Cognito only. For a separate end-to-end HTTP API pass, verify that the deployed dev login chain omits request bodies, bearer tokens, session data and authentication responses from logs first. Use `--http` in place of `--cognito-only` to exercise the dev API at `https://api.tpet.aws-educate.tw/dev/auth` and validate `is-logged-in` and `users/me`. A dedicated profile in the dev user table is required for the full profile check. The optional `--expect-no-profile` mode explicitly expects a missing test profile and cannot count as a successful profile lookup.

Record only the environment, stage, type of check, status and timing. These checks do not validate the UI, MFA, password recovery or service account refresh.
