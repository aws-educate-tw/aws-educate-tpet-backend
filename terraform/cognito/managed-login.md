# TPET managed login in dev (SCRUM-807)

Use the existing dev pool in us-east-1 and the Outline lab on localhost:3810.
The TPET site still uses its password client and the separate SCRUM-800 custom
challenge client. The lab uses Cognito's native email code and passkey options.
The two email flows are independent. Passkeys belong to this exact dev login
hostname and will not work on a production hostname.

## Mobile trial on the existing Netlify PR #139

Only the exact alias in `email_login.tf` is eligible. Its public code client
uses the same managed login domain, registration page and pre-authentication
checks. It has no secret, localhost or wildcard callbacks. The fixed dev
website and Outline retain their existing clients. No user pool, SES or DNS
change is part of this trial. For email use the custom TPET option in Tokyo.

Review each saved dev plan before applying. With independent native email
setup pending, scope changes to the preview client, the existing email
trigger, the preview branding and finally the email API. Apply the guard
before exposing the new client. Deploy the auth logging correction and pin
only the public email and preview IDs alongside the original password ID in
the dev authorizer. Check the password baseline again. Verify the reviewed
frontend alias before switching the email API's single origin. Confirm
both callbacks, logout, delivery and protected access from the same site.

To retire the trial, turn off the preview build exception, remove the
preview ID from the dev authorizer and restore the approved email origin.
Review the removal of just the preview branding and client, and verify the
trigger no longer references the client. Keep the password client and
the rest of the pool unchanged. Full pool plans still require regional SES.

## Native email delivery

The existing dev pilot already has three factors configured. Do not replay
the initial setup below on that pool. Keep the current dev flags in
`dev.tfvars`. Publishing the website must precede the switch from the local
email origin to the fixed dev origin. Persist approved site flags in the
same file at rollout to prevent a later plan from reverting them.

Native email OTP [requires an Amazon SES configuration](https://docs.aws.amazon.com/cognito/latest/developerguide/user-pool-email.html).
The separate SCRUM-800 sender in Tokyo does not configure Cognito.
Before an active plan, verify the AWS account, SES production access and
the shared domain in us-east-1. Both sending and identity verification must
be enabled. If missing, stop and coordinate with the shared email stack
owner. The Tokyo Easy DKIM identity can be used as a
[replica parent](https://docs.aws.amazon.com/ses/latest/dg/send-email-authentication-dkim-deed.html)
after approval. Do not create a second owner for the shared domain here.

The active plan reads that verified identity and sets the dev user pool to
`DEVELOPER` with `no-reply@aws-educate.tw`. Review the Cognito email service
role requirement, quotas and sending costs. The sender is pool-wide, so test
both receipt of a native code and password recovery. Keep the original
password client unchanged. Do not rely on a code-entry screen as delivery evidence.

## Initial setup for an inactive dev pool

1. Follow the [dev runbook](email_login/README.md) with Terraform 1.13.4.
   Keep the live email origin and feature flag. For the current local lab
   use `-var=email_login_origin=http://localhost:3000 -var=email_login_enabled=true`.
   Verify the account, pool, prefix, absence of a custom domain or unrelated
   pre-authentication hook, client inventory, registry and optional TOTP.
   Record the original password baseline with the
   [disposable fixture](../../tests/email_login_regression/README.md).
2. Review and apply a dev plan with `-var=dev_managed_login=prepare -var=dev_web_login_check=false`. This
   styles the legacy hosted client and attaches a guard on the existing
   trigger function. The guard restricts new Outline sign-ins to confirmed,
   email-verified users outside the automation registry. It leaves the
   original password and custom clients alone. This hook runs on new
   authentications across the pool, so a Lambda outage can affect password
   sign-in. It does not filter an existing managed-login SSO cookie.
   Check propagation, the deployed registry and the original password login.
3. In the documentation repository follow the SCRUM-807 instructions under
   `terraform/cognito`. Use the existing dev prefix and the same Outline
   callback. Check the branded page and a password round trip in a fresh
   browser. Switching login versions invalidates the hosted login cookie.
4. Plan again with `-var=dev_managed_login=active -var=dev_web_login_check=false`. Verify the expected
   three factors and the exact prefix RP ID with user verification required.
   Only the Outline client opts in to choice-based authentication. Keep
   password plus TOTP for users with configured MFA. Review the saved plan
   before applying. Never apply a plan that replaces the domain or clients,
   changes unrelated tags, or removes a challenge hook.

When unrelated SSM tag drift is present, isolate the above changes using
`-target=module.email_login -target=aws_cognito_user_pool.aws_educate_tpet_cognito_user_pool -target=aws_cognito_managed_login_branding.legacy`
and review the full follow-up plan. Retain the active variables on subsequent
dev runs. Verify the original client, token continuity and subject, the real
Outline callback for each eligible method, and the website password fallback.
Use a fresh browser session for each sign-in and keep test secrets out of logs.

## Isolated web client (SCRUM-808)

Keep the existing active managed login and SCRUM-800 origin and feature
switches. For the Phase 1 check also set `-var=dev_web_login_check=true`.
By default the confidential code client is restricted to localhost:3820. The
managed login style depends on the existing trigger deployment. Deploy
only after reviewing the saved plan. Expect two new resources and two
function updates from the shared zip. The web and Outline clients use
the same eligibility checks. The website and API authorizer are unchanged.

If unrelated SSM drift remains, scope the saved plan to
`-target=module.email_login -target=aws_cognito_managed_login_branding.web_check`
and run a full follow-up plan. Retain the flag on subsequent runs while
the lab is needed. Check the original password client before and after
deployment. Never run the local harness using production settings.

### Existing dev website

The separate mobile deployment has been retired. Use the existing Netlify
site on dev-new. After approval and publication of the frontend change,
set only the additional flag `-var=dev_site_passkey=true` on the dev plan.
Review the web client for exactly two new callback URLs on the fixed
tpet-dev.aws-educate.tw host. Do not allow a preview URL. See the website's
`tests/passkey.md` for activation, verification and how to switch it off.
No API Gateway, Lambda or identity changes are required for the website.
To undo the change, disable the site's private runtime configuration first
and set the flag back to false. Keep the other dev login flags unchanged.

To remove the entire lab, stop its process first, keep the SCRUM-807 and SCRUM-800
flags unchanged, set only `dev_web_login_check=false` and review the plan
for removal of the web style, its client and its guard configuration. Do not
remove the Outline domain, other clients or registered passkeys.

### Enable website sessions (after Phase 1)

Keep the approved check-only setup until physical-device, email, password
and client-isolation checks pass. Verify that authentication logs omit
request bodies, authorization headers and Cognito responses. Review separate
saved plans for the Cognito and Lambda authorizer roots. Never apply these
flags to another account or production. No new hosting is required.

1. For the existing SCRUM-800 client, record the public output
   `dev_email_login_client_id`. Set the matching input on the dev authorizer
   before testing email access. Keep the original password ID from SSM.
2. Retain all active dev flags, `dev_site_passkey=true` and the canonical
   email origin. After approval set `dev_site_signin=true`. Confirm the plan
   removes localhost callbacks from the web client, keeps both reviewed site
   callbacks and sets the only logout URL to `https://tpet-dev.aws-educate.tw/login`.
   Only the web client's access token lifetime changes to 60 minutes.
3. Pin the resulting public `dev_site_login_client_id` as the matching dev
   authorizer input, retaining the email input. Never allow the Outline client.
   Review the authorizer plan and verify a protected read with each approved
   method and the same user profile before wider rollout.
4. Enable session creation in the published site's private Functions settings.
   Verify fresh logins, cancellation, logout and actual protected access. A
   profile lookup alone does not prove API authorization.

For rollback, disable session creation in the site first, remove the site
client ID from the dev authorizer and verify password and email access.
Only then restore check-only callbacks with `dev_site_signin=false`.

## Roll back

Restore `prepare` and check password login. In the documentation root restore
classic login and the refresh-only Outline client before selecting `off` here.
Keep the domain, app clients, registered credentials and MFA settings. Check
the password baseline and SCRUM-800 again. Do not deploy these changes to prod.
