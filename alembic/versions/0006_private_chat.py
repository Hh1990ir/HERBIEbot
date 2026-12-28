"""Additive private-chat (Eitaa PV) schema.

Creates four new tables (settings, allowlist contacts, messages, video jobs).
No existing table or row is modified.  SQLite + PostgreSQL compatible.

Revision ID: 0006_private_chat
Revises: 0005_part10_runtime
"""

from alembic import op
import sqlalchemy as sa

revision = "0006_private_chat"
down_revision = "0005_part10_runtime"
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
    op.create_table(
        "private_chat_settings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("ai_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("video_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_by", sa.String(length=100), nullable=True),
        *_stamp_columns(),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "private_chat_contacts",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("peer_id", sa.String(length=100), nullable=False),
        sa.Column("first_name", sa.String(length=120), nullable=True),
        sa.Column("last_name", sa.String(length=120), nullable=True),
        sa.Column("username", sa.String(length=120), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("added_by", sa.String(length=100), nullable=True),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
        *_stamp_columns(),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", name="uq_private_chat_contacts_user_id"),
    )
    op.create_index(
        op.f("ix_private_chat_contacts_user_id"),
        "private_chat_contacts",
        ["user_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_private_chat_contacts_peer_id"),
        "private_chat_contacts",
        ["peer_id"],
    )

    op.create_table(
        "private_chat_messages",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("contact_id", _UUID, nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("peer_id", sa.String(length=100), nullable=False),
        sa.Column("direction", sa.String(length=8), nullable=False, server_default="in"),
        sa.Column("message_id", sa.String(length=128), nullable=True),
        sa.Column("reply_to_message_id", sa.String(length=128), nullable=True),
        sa.Column("message_type", sa.String(length=30), nullable=False, server_default="text"),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("media", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="received"),
        sa.Column("intent", sa.String(length=60), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(
            ["contact_id"], ["private_chat_contacts.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_private_chat_messages_contact_id"),
        "private_chat_messages",
        ["contact_id"],
    )
    op.create_index(
        op.f("ix_private_chat_messages_user_id"),
        "private_chat_messages",
        ["user_id"],
    )
    op.create_index(
        op.f("ix_private_chat_messages_created_at"),
        "private_chat_messages",
        ["created_at"],
    )

    op.create_table(
        "private_video_jobs",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("contact_id", _UUID, nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("peer_id", sa.String(length=100), nullable=False),
        sa.Column("source_message_id", sa.String(length=128), nullable=True),
        sa.Column("source_mid", sa.String(length=128), nullable=True),
        sa.Column("source_server_id", sa.Integer(), nullable=True),
        sa.Column("media_key", sa.String(length=160), nullable=True),
        sa.Column("filename", sa.String(length=255), nullable=True),
        sa.Column("mime_type", sa.String(length=120), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("frames_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="analyzing"),
        sa.Column("analysis_text", sa.Text(), nullable=True),
        sa.Column("proposed_caption", sa.Text(), nullable=True),
        sa.Column("approved_caption", sa.Text(), nullable=True),
        sa.Column("outbox_item_id", sa.String(length=80), nullable=True),
        sa.Column("result_detail", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(
            ["contact_id"], ["private_chat_contacts.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_private_video_jobs_contact_id"),
        "private_video_jobs",
        ["contact_id"],
    )
    op.create_index(
        op.f("ix_private_video_jobs_user_id"),
        "private_video_jobs",
        ["user_id"],
    )
    op.create_index(
        op.f("ix_private_video_jobs_outbox_item_id"),
        "private_video_jobs",
        ["outbox_item_id"],
    )


def downgrade() -> None:
    op.drop_table("private_video_jobs")
    op.drop_table("private_chat_messages")
    op.drop_table("private_chat_contacts")
    op.drop_table("private_chat_settings")
