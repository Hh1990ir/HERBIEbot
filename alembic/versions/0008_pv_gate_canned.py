"""Additive PV download-gate + feature-locks + ready-messages schema.

Adds:
* ``private_chat_settings`` feature locks and the optional download gate:
  ``web_search_enabled`` / ``canned_enabled`` / ``nontext_reply_enabled``
  toggles plus ``download_gate_enabled`` / ``download_gate_text``,
* ``private_chat_contacts`` download-gate review state
  (``download_approved`` / ``download_gate_status`` / ``download_gate_note`` /
  ``download_gate_requested_at`` / ``download_gate_decided_at`` /
  ``download_gate_decided_by``),
* ``pv_canned_messages`` (dashboard-authored "ready" messages with their own
  interval, broadcast to all active PV users by the background worker).

No existing table is dropped and no row is modified.  SQLite + PostgreSQL
compatible.

Revision ID: 0008_pv_gate_canned
Revises: 0007_pv_downloader
"""

from alembic import op
import sqlalchemy as sa

revision = "0008_pv_gate_canned"
down_revision = "0007_pv_downloader"
branch_labels = None
depends_on = None

_NOW = sa.text("CURRENT_TIMESTAMP")
_UUID = sa.String(length=36)


def _stamp_columns():
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
    ]


def upgrade() -> None:
    # --- additive columns on existing PV tables -------------------------
    with op.batch_alter_table("private_chat_settings") as batch:
        batch.add_column(
            sa.Column("web_search_enabled", sa.Boolean(), nullable=False, server_default=sa.true())
        )
        batch.add_column(
            sa.Column("canned_enabled", sa.Boolean(), nullable=False, server_default=sa.true())
        )
        batch.add_column(
            sa.Column(
                "nontext_reply_enabled", sa.Boolean(), nullable=False, server_default=sa.true()
            )
        )
        batch.add_column(
            sa.Column(
                "download_gate_enabled", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )
        batch.add_column(sa.Column("download_gate_text", sa.Text(), nullable=True))
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.add_column(
            sa.Column(
                "download_approved", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )
        batch.add_column(
            sa.Column(
                "download_gate_status", sa.String(length=20), nullable=False, server_default="none"
            )
        )
        batch.add_column(sa.Column("download_gate_note", sa.Text(), nullable=True))
        batch.add_column(
            sa.Column("download_gate_requested_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(
            sa.Column("download_gate_decided_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch.add_column(
            sa.Column("download_gate_decided_by", sa.String(length=100), nullable=True)
        )

    op.create_table(
        "pv_canned_messages",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("interval_minutes", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(length=100), nullable=True),
        *_stamp_columns(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_pv_canned_messages_next_run_at"), "pv_canned_messages", ["next_run_at"]
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_pv_canned_messages_next_run_at"), table_name="pv_canned_messages"
    )
    op.drop_table("pv_canned_messages")
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.drop_column("download_gate_decided_by")
        batch.drop_column("download_gate_decided_at")
        batch.drop_column("download_gate_requested_at")
        batch.drop_column("download_gate_note")
        batch.drop_column("download_gate_status")
        batch.drop_column("download_approved")
    with op.batch_alter_table("private_chat_settings") as batch:
        batch.drop_column("download_gate_text")
        batch.drop_column("download_gate_enabled")
        batch.drop_column("nontext_reply_enabled")
        batch.drop_column("canned_enabled")
        batch.drop_column("web_search_enabled")
