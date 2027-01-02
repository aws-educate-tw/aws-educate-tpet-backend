# Email service

![](../../imgs/TPET-v2-email-service.jpg)

After the Preview API is ready, the pull request workflow runs Newman followed by Bruno against Preview.

## Email open tracking (SCRUM-145)

An open means the SES tracking image was requested. Image blocking can hide real opens and mail clients can preload images. The send history reports the first and most recent image requests and the count of distinct open notifications per attempt. The absence of a signal leaves readership unknown.

### Rollout and pause

The approved Preview trial uses 90 days of retention. Its only eligible recipients are testers who explicitly opt in and send a regular email to their signed-in mailbox. The API checks every spreadsheet row and the worker checks the actual destination against the stored sender again. The sender automatically inserts a tracking notice. The trial excludes RSVP, direct API recipients, CC and BCC. Dev and production remain disabled.

1. Apply Alembic revision `23c9c45e28b1` before updating the service, even when tracking is off. The sender and history queries read the new columns. Existing runs default to `track_opens=false`.
2. Confirm the recipient notice and retention period before enabling tracking. The Terraform defaults are `enable_open_tracking=false` and `open_tracking_retention_days=0`. A whole number of retention days greater than the 60-day SES tracking window provisions the event path and daily cleanup. Review the target environment's plan first.
3. Enable the backend flag before building the UI with `NEXT_PUBLIC_EMAIL_OPEN_TRACKING_ENABLED=true`. Senders must still request `track_opens: true` per EMAIL or RSVP run. Each eligible HTML message must have one recipient and no CC or BCC.
4. To pause new tracking, disable the backend flag and hide the UI control. Keep the retention setting until all attempts have expired and cleanup has run. Zero removes the event path and cleanup schedule.

### Data flow

Before each tracked send, the worker stores a random attempt ID and supplies it as an SES tag. The Tokyo configuration set publishes Open, Delivery and Bounce events to a dedicated SNS topic. The consumer stores only the notification ID, attempt ID, event kind and UTC timestamp. A repeated SNS ID has no effect. A send response or its first event can confirm SES acceptance once. Delivery and bounce describe what happened after acceptance.

If a confirmed SES result cannot be saved, the worker queues only the result for another database write. Replaying that record never invokes SES. A reservation keyed to the original queue message prevents a second tracked send on redelivery. A deliberate resend gets a new reservation. If the SES result is uncertain, the attempt stays pending until a matching notification arrives. If both storage and the queue handoff fail, inspect the dead-letter queue and reconcile the original attempt before considering a resend.

Only the run owner can retrieve tracked history. After 60 days, an accepted attempt without an open shows as ended. At expiration, history hides the timestamps immediately. The daily job deletes the attempt and its events and leaves an expiration marker.

### History API

For the owner of a tracked run, `open_summary` reports `opened_count`, `delivered_count`
and `unique_open_rate` (a fraction, null without deliveries). Each retained send with
a Delivery counts once. Only those with an Open also count in the numerator.
A later bounce does not erase a delivery. The summary covers the entire run,
regardless of filters and pagination. Untracked runs return a null summary.

Each `open_tracking` entry has an `OpenTrackingStatus`, `first_opened_at`,
`last_opened_at` and `open_count`. Opens before delivery appear immediately.
Each attempt expires separately after 90 days in Preview. Expired records
contribute no counts or timestamps. Distinct SNS notification IDs count separately.

### Local checks

Run from the repository root with the Python test dependencies installed. The PostgreSQL check also requires Alembic, SQLAlchemy and a cached `postgres:16-alpine` image. Its disposable container has networking disabled.

```sh
python -m pytest -q tests/email_service/test_open_tracking.py tests/email_service/test_tracking_sender.py
RUN_TRACKING_POSTGRES=1 python -m pytest -q -s tests/email_service/test_tracking_postgres.py
cd src/email_service/terraform
terraform init -backend=false -lockfile=readonly
terraform fmt -check -recursive
terraform validate
terraform test -var-file=dev.tfvars
```

The PostgreSQL test prints a synthetic NDJSON path. Pipe that file to `metrics -stdin` from `analytics-service` v0.1.0. Expect 96 deliveries, 4 bounces and 72 estimated opens across 48 distinct sends with a signal. The [projection](db/tracking_metrics.sql) binds one authorized run and omits message content, addresses and transport metadata. Keep these pseudonymous exports private. The application does not send them to a remote analytics endpoint.

### Container deployment checks

For a review before deployment, add the `hold/email-preview` label before pushing.
Removing that label triggers the Preview job. The label does not stop a running
job. Check for other users of the shared Preview before releasing the hold.

Each container gets a tag derived from its own build context. Terraform waits
for the pushes, resolves those tags in ECR and pins the Lambda functions by
digest. After apply, the workflow compares the Terraform manifest, the current
ECR tags and Lambda's resolved image URIs before running API checks. A mismatch
fails the deployment even if the health endpoint succeeds.

To repeat the read-only check from an initialized Preview Terraform directory,
run `AWS_REGION=us-west-1 python3 verify_images.py preview` with the Preview
backend selected. If a check fails, inspect the affected function, tag and
digest before redeploying. Do not replay a send to test deployment health.
