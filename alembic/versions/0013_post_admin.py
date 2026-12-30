"""«ادمین پست» (post-admin) tables (Section 5).

Additive only (no existing table/row is touched):

* ``post_admin_settings`` — singleton master switch, Telegram-source switch and
  the admin-editable post-admin volume/rate tables.
* ``post_admin_sources`` — per-user or global source channels (Telegram/Eitaa).
* ``post_admin_requests`` — one post-copy job with its saved answers, schedule
  and delivery counters.

SQLite + PostgreSQL compatible.  Telegram secrets are environment-only.

Revision ID: 0013_post_admin
Revises: 0012_pv_addons_pricing
"""

from alembic import op
import sqlalchemy as sa

revision = "0013_post_admin"
down_revision = "0012_pv_addons_pricing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Per-user post-admin plan (Section 5/6).  Additive nullable column: NULL
    # means the user is not post-admin enabled.
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.add_column(sa.Column("post_admin_plan", sa.String(length=20), nullable=True))

    op.create_table(
        "post_admin_settings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "telegram_enabled", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("volumes", sa.JSON(), nullable=False),
        sa.Column("prices", sa.JSON(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("updated_by", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "post_admin_sources",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("contact_id", sa.String(length=36), nullable=True),
        sa.Column("owner_user_id", sa.String(length=100), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("link", sa.Text(), nullable=False),
        sa.Column("platform", sa.String(length=20), nullable=False, server_default="telegram"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("joined", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["contact_id"], ["private_chat_contacts.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_post_admin_sources_contact_id", "post_admin_sources", ["contact_id"]
    )
    op.create_index(
        "ix_post_admin_sources_owner_user_id", "post_admin_sources", ["owner_user_id"]
    )

    op.create_table(
        "post_admin_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("contact_id", sa.String(length=36), nullable=True),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("peer_id", sa.String(length=100), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("source_id", sa.String(length=36), nullable=True),
        sa.Column("source_ref", sa.Text(), nullable=True),
        sa.Column("source_title", sa.String(length=300), nullable=True),
        sa.Column("sample_text", sa.Text(), nullable=True),
        sa.Column("sample_media", sa.JSON(), nullable=False),
        sa.Column("target_kind", sa.String(length=20), nullable=False, server_default="repo"),
        sa.Column("target_peer_id", sa.String(length=100), nullable=True),
        sa.Column("target_title", sa.String(length=300), nullable=True),
        sa.Column("schedule_mode", sa.String(length=20), nullable=False, server_default="immediate"),
        sa.Column("interval_minutes", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("posts_per_run", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("run_hour", sa.Integer(), nullable=False, server_default="9"),
        sa.Column("run_minute", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("entries", sa.JSON(), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("run_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sent_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["contact_id"], ["private_chat_contacts.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["source_id"], ["post_admin_sources.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_post_admin_requests_contact_id", "post_admin_requests", ["contact_id"]
    )
    op.create_index("ix_post_admin_requests_user_id", "post_admin_requests", ["user_id"])
    op.create_index("ix_post_admin_requests_source_id", "post_admin_requests", ["source_id"])
    op.create_index(
        "ix_post_admin_requests_next_run_at", "post_admin_requests", ["next_run_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_post_admin_requests_next_run_at", table_name="post_admin_requests")
    op.drop_index("ix_post_admin_requests_source_id", table_name="post_admin_requests")
    op.drop_index("ix_post_admin_requests_user_id", table_name="post_admin_requests")
    op.drop_index("ix_post_admin_requests_contact_id", table_name="post_admin_requests")
    op.drop_table("post_admin_requests")
    op.drop_index("ix_post_admin_sources_owner_user_id", table_name="post_admin_sources")
    op.drop_index("ix_post_admin_sources_contact_id", table_name="post_admin_sources")
    op.drop_table("post_admin_sources")
    op.drop_table("post_admin_settings")
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.drop_column("post_admin_plan")
