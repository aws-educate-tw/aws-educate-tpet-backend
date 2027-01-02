# TPET email sign-in pilot (SCRUM-800)

This pilot uses the existing dev pool in us-east-1 and one additional client limited to CUSTOM_AUTH. The original password client, SSM paths, login handler and service-account jobs remain independent. The only new pool hooks are Define, Create and Verify Auth Challenge. They run in one Lambda and accept requests for the email client only. Keep the old login form as the default.

## Run in dev

Use the TPET dev AWS profile, Python with boto3 and Terraform 1.13.4. Work from the backend repository. Keep saved plans outside Git in a private directory. Email sign-in is off by default. Enabling it applies to all existing eligible users. There is no individual enrollment step. Before testing, check the dev pool ID, existing clients, identity policy, SES sender and any existing hooks. Stop if the pool has unrelated custom triggers.

```sh
umask 077
cd terraform/cognito
export AWS_REGION=us-east-1
aws sts get-caller-identity --query Account
python email_login/bootstrap_key.py
python email_login/package.py
terraform init -reconfigure -backend-config=dev.tfbackend -lockfile=readonly
terraform validate
terraform plan -var-file=dev.tfvars -var=email_login_enabled=true -out="$PLAN"
terraform show "$PLAN"
```

The bootstrap creates a SecureString once and never reads or overwrites its value. The Lambda runtime retrieves it through its role. During planning, Terraform reads account names under the dev service account prefix in Secrets Manager. It never requests secret values. Check that the registry includes every account in the automated refresh job and any manually provisioned service identities. Reapply after adding a service account, before enabling a verified mailbox on that account. A missing registry disables email sign-in. The delivery worker and the verification trigger resolve the canonical username and require an enabled, confirmed user with a matching verified email, no MFA and no service identity. The verified subject must match the subject recorded when the message was sent. The shared sender is verified in ap-northeast-1. SES delivery runs separately from the request through an asynchronous invocation of the API Lambda. The deployment creates no SES identities and changes no DNS records.

Review the saved plan before applying it with `terraform apply "$PLAN"`. Require the default tags, no deletions, no unexpected client or pool changes and no deletion of the retired table. Compare the live pool settings and the original client before and after deployment. When unrelated SSM tag drift is present, isolate the pilot rollout with `-target=module.email_login -target=aws_cognito_user_pool.aws_educate_tpet_cognito_user_pool` and review a full follow-up plan without applying unrelated changes. Regenerate the zip before every plan. Never reuse dev plans in other environments.

For local integration on the same machine, use `-var=email_login_origin=http://localhost:3000` and start the frontend on loopback with the same origin. Local links require that machine. The [mobile trial](../managed-login.md) uses the single approved PR #139 alias instead. Restore the canonical dev origin when the shared site is deployed.

The Next.js dev site reads `EMAIL_LOGIN_API_URL` from the `dev_email_login_api` output and `EMAIL_LOGIN_ORIGIN` from the exact dev site origin. The API expects JSON POST requests to `/request`, `/preview` and `/verify`. It does not set browser cookies. The same-origin Next.js action sets the session cookies after a successful verification. The opt-in page is `/login?emailLogin=1`. Preview shows a masked destination. Only explicit confirmation signs in the receiving browser. There is no polling or transfer of a session between devices.

The request accepts an optional protected TPET pathname. It stores only a recognized route, without query parameters or a fragment. The verification response supplies that destination on either device and defaults to `/emailService`. A resend during cooldown returns the remaining wait. It resumes the previous request only when the same browser still has its matching request ID and never extends expiration.

Verification failures have a five-second minimum response time to cover normal Cognito processing. Check elapsed times separately under dev load, including cold starts. Slow dependencies can exceed this minimum. HTTP 400 means invalid or expired input. HTTP 503 means the feature or a dependency is unavailable.

Before enabling shared dev email sign-in, review the shared authorizer's access-token type and approved app clients, and deploy the separate log cleanup. Confirm compatibility with all existing clients, including password sign-in and automated refresh jobs.

## Validate and roll back

Run `python -m pytest tests/email_login` from the backend root. Follow `tests/email_login_regression/README.md` for the password baseline. Test the email link, OTP, old session, identity and normal protected APIs on a disposable fixture. Keep sensitive data out of evidence. Never use real password or bearer traffic on an application path that still logs request bodies or headers.

Each request invalidates the preceding generation when a resend is accepted. One record stores the delivery window and keyed proof digests. Recheck expiration at redemption because TTL deletion can lag. Five wrong codes exhaust the OTP for that generation. Either successful proof consumes both. If delivery or the final Cognito response fails, wait for the resend interval and request another email. Monitor the dev API Lambda error alarm, SES delivery metrics and both functions' durations. The alarms publish state changes to `dev-slack-notification`. Verify a confirmed subscription separately before relying on Slack delivery.

## Dev safeguards (SCRUM-809)

- Enable `PreventUserExistenceErrors` on the existing dev password client. The client ID, enabled flows, token lifetimes and callbacks must stay unchanged. The dev password handler in PR #293 maps unknown accounts and rejected passwords to the same public response. Test first login, reset, a previously issued token and a fresh password session.
- If the regional sender blocks full pool planning, leave the pool untouched. For isolated maintenance, resolve the password client's `user_pool_id` from the same `existing_dev_pool` SSM data source as the other dev clients in a local Terraform override. Target only that client, verify the live pool ID and allow only the existence-error setting to change. Remove the override immediately after applying the saved plan. Never apply a full plan with the override.
- The API and trigger use `email_login_challenge` with the original partition key and TTL. During a table switch, grant both functions access to both tables temporarily. Pause only the email API and drain in-flight work. Check both unexpired verification and resend windows with consistent reads. Wait for both to reach zero before switching, then restore the API and narrow both policies. On rollback, follow the same sequence in reverse. Never restore a stale challenge or lose an active resend window. Keep the retired table intact. A full module apply releases the old Terraform binding without deleting that table.
- Each dev client has a separate 10-minute failure alarm. Count attempts using the sample count of Cognito `SignInSuccesses`, and successful attempts using its sum. The email API records one anonymous zero or one per completed POST verification (400 or 200), including rejections before Cognito. Each route alerts at 10 or more attempts with at least 50% failures. Idle periods do not count as attempts. Review the Lambda error alarm separately.

To stop email sign-in, set `email_login_enabled=false` in a new dev plan and remove the two email environment variables from the dev web deployment. Review that only the two email Lambdas change in the module. After applying, expect HTTP 503 on the email route and successful password login with the original client. Disabling email sign-in does not revoke existing sessions. Remove only disposable fixtures you created. Keep public release blocked until all SCRUM-800 acceptance checks pass, including access-token client compatibility, MFA, service-account classification and log hygiene.

## Dev IP limits (SCRUM-809)

The password and email handlers share `src/login_rate_limit.py` and a dev-only DynamoDB table, `login_rate_limit`. Run `python scripts/bootstrap_login_limit_key.py` from the backend root with the dev account and deploy the auth-service table from [#293](https://github.com/aws-educate-tw/aws-educate-tpet-backend/pull/293) first. Terraform checks the live table schema and the parameter type without decrypting the key. Check both roles can update this table and read only the designated signing parameter for this feature. Rebuild the email ZIP before planning. Both handlers depend on the same module and key.

The handlers count incoming POST requests before validating credentials or sending mail. Each UTC minute allows 30 password submissions, 10 email requests and 30 combined link previews and verifications per source. A conditional DynamoDB update enforces the cap. The minute is part of the key, so delayed TTL deletion cannot extend the limit. A full bucket returns 429 with the seconds remaining in `Retry-After`. Failure to obtain a source or use the counter returns 503. Monitor these responses before expanding beyond dev.

The fixed mobile preview fetches an anonymous signed source receipt directly from the gateway with no credentials, cookies or referrer. Only that minute's keyed pseudonym is forwarded by the server action. The receipt confers no authentication or authorization. If the receipt is unavailable, invalid or expired, the gateway peer is still limited. The password service considers only the final viewer hop from AWS CloudFront origin-facing networks. Refresh that prefix list with regular dev plans. A shared network can consume a shared quota. Passkey callbacks, existing sessions and IAM-invoked service refreshes are unchanged. Direct Cognito traffic is outside these HTTP routes.

Check the dev limits with empty JSON bodies and confirm no delivery or authentication takes place. Recheck the normal form after the minute changes. To roll back, restore the previous login image and email package before retiring any key, route, role permission or table. The preview can omit receipts while the older services are active.
