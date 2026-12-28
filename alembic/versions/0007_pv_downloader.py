"""Additive PV chatbot/downloader schema.

Adds:
* ``private_chat_settings.open_access`` / ``downloader_enabled`` (open-access
  PV chatbot + media downloader switches),
* ``private_chat_contacts.blocked`` / ``auto_discovered`` (refuse one user in
  open mode; mark auto-registered chatbot contacts),
* ``pv_download_requests`` + ``pv_download_items`` (interactive downloader
  sessions and the per-post archive).

No existing table is dropped and no row is modified.  SQLite + PostgreSQL
compatible.

Revision ID: 0007_pv_downloader
Revises: 0006_private_chat
"""

from alembic import op
import sqlalchemy as sa

revision = "0007_pv_downloader"
down_revision = "0006_private_chat"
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
            sa.Column("open_access", sa.Boolean(), nullable=False, server_default=sa.true())
        )
        batch.add_column(
            sa.Column(
                "downloader_enabled", sa.Boolean(), nullable=False, server_default=sa.true()
            )
        )
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.add_column(
            sa.Column("blocked", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch.add_column(
            sa.Column(
                "auto_discovered", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )

    op.create_table(
        "pv_download_requests",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("contact_id", _UUID, nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("peer_id", sa.String(length=100), nullable=False),
        sa.Column(
            "status", sa.String(length=32), nullable=False, server_default="awaiting_selection"
        ),
        sa.Column("source_kind", sa.String(length=20), nullable=False, server_default="url"),
        sa.Column("source_ref", sa.Text(), nullable=True),
        sa.Column("source_title", sa.String(length=300), nullable=True),
        sa.Column("extractor", sa.String(length=120), nullable=True),
        sa.Column("entries", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("selected", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("quality", sa.String(length=40), nullable=True),
        sa.Column("caption_lang", sa.String(length=40), nullable=True),
        sa.Column("caption_mode", sa.String(length=20), nullable=False, server_default="auto"),
        sa.Column("total_items", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("done_items", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_items", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(
            ["contact_id"], ["private_chat_contacts.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_pv_download_requests_contact_id"), "pv_download_requests", ["contact_id"]
    )
    op.create_index(
        op.f("ix_pv_download_requests_user_id"), "pv_download_requests", ["user_id"]
    )
    op.create_index(
        op.f("ix_pv_download_requests_status"), "pv_download_requests", ["status"]
    )

    op.create_table(
        "pv_download_items",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("request_id", _UUID, nullable=False),
        sa.Column("contact_id", _UUID, nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("peer_id", sa.String(length=100), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("source_id", sa.String(length=160), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("is_short", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("quality", sa.String(length=40), nullable=True),
        sa.Column("caption_lang", sa.String(length=40), nullable=True),
        sa.Column("caption", sa.Text(), nullable=True),
        sa.Column("file_path", sa.Text(), nullable=True),
        sa.Column("file_name", sa.String(length=255), nullable=True),
        sa.Column("mime_type", sa.String(length=120), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("outbox_item_id", sa.String(length=80), nullable=True),
        sa.Column("result_detail", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(
            ["request_id"], ["pv_download_requests.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["contact_id"], ["private_chat_contacts.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_pv_download_items_request_id"), "pv_download_items", ["request_id"]
    )
    op.create_index(
        op.f("ix_pv_download_items_contact_id"), "pv_download_items", ["contact_id"]
    )
    op.create_index(
        op.f("ix_pv_download_items_user_id"), "pv_download_items", ["user_id"]
    )
    op.create_index(
        op.f("ix_pv_download_items_outbox_item_id"), "pv_download_items", ["outbox_item_id"]
    )
    op.create_index(
        op.f("ix_pv_download_items_status"), "pv_download_items", ["status"]
    )


def downgrade() -> None:
    op.drop_table("pv_download_items")
    op.drop_table("pv_download_requests")
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.drop_column("auto_discovered")
        batch.drop_column("blocked")
    with op.batch_alter_table("private_chat_settings") as batch:
        batch.drop_column("downloader_enabled")
        batch.drop_column("open_access")
