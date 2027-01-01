"""Add opt-in email tracking and expiring per-send events."""

import sqlalchemy as sa
from alembic import op

revision = "23c9c45e28b1"
down_revision = "04f500e37e18"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "runs",
        sa.Column(
            "track_opens", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column(
        "emails",
        sa.Column(
            "tracking_expired", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.execute("""
        CREATE TABLE email_send_attempts (
            tracking_id VARCHAR(32) PRIMARY KEY,
            email_id VARCHAR(255) NOT NULL REFERENCES emails(email_id) ON DELETE CASCADE,
            attempted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at TIMESTAMPTZ NOT NULL,
            state VARCHAR(12) NOT NULL DEFAULT 'PENDING' CHECK (state IN ('PENDING','ACCEPTED','FAILED')),
            ses_message_id VARCHAR(255),
            CHECK (expires_at > attempted_at)
        )
    """)
    op.execute("""
        CREATE INDEX idx_attempts_email ON email_send_attempts(email_id, attempted_at)
    """)
    op.execute("""
        CREATE INDEX idx_attempts_expiry ON email_send_attempts(expires_at)
    """)
    op.execute("""
        CREATE TABLE email_tracking_events (
            event_id VARCHAR(32) PRIMARY KEY,
            tracking_id VARCHAR(32) NOT NULL REFERENCES email_send_attempts(tracking_id) ON DELETE CASCADE,
            event_type VARCHAR(16) NOT NULL CHECK (event_type IN ('email.open','email.delivery','email.bounce')),
            occurred_at TIMESTAMPTZ NOT NULL
        )
    """)
    op.execute("""
        CREATE INDEX idx_tracking_events_attempt ON email_tracking_events(tracking_id, event_type, occurred_at)
    """)


def downgrade() -> None:
    op.drop_table("email_tracking_events")
    op.drop_table("email_send_attempts")
    op.drop_column("emails", "tracking_expired")
    op.drop_column("runs", "track_opens")
