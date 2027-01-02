-- Bind one authorized TPET run. Export the single column as raw NDJSON for
-- analytics-service metrics v0.1.0. Never include the SNS envelope or tracking tag.
SELECT json_build_object(
    'type', ev.event_type,
    'event_id', ev.event_id,
    'occurred_at', to_char(ev.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
    'target_id', e.run_id,
    'recipient_id', e.email_id
) AS event
FROM email_tracking_events ev
JOIN email_send_attempts a USING (tracking_id)
JOIN emails e USING (email_id)
WHERE e.run_id = :run_id AND a.expires_at > now()
  AND e.run_id ~ '^[0-9a-f]{32}$' AND e.email_id ~ '^[0-9a-f]{32}$'
ORDER BY ev.occurred_at, ev.event_id;
