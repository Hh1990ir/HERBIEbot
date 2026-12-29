"""Per-user download-limit override + saved download presets/queue.

Additive only (no existing table/row is touched):

* ``private_chat_contacts`` gains ``download_limit_override`` (nullable int;
  NULL = use the plan limit, 0 = unlimited, any other value = that many posts)
  and ``download_quota_reset_at`` (nullable; the month's usage counter restarts
  from this timestamp so an admin can "reset" a user's quota).
* a new ``pv_download_presets`` table stores the dashboard-managed "ready"
  download recipes and a user's default profile, so a user does not have to
  re-select quality/count/part/language/tag each time.

SQLite + PostgreSQL compatible.

Revision ID: 0010_pv_limits_presets
Revises: 0009_subscriptions
"""

from alembic import op
import sqlalchemy as sa

revision = "0010_pv_limits_presets"
down_revision = "0009_subscriptions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.add_column(sa.Column("download_limit_override", sa.Integer(), nullable=True))
        batch.add_column(
            sa.Column("download_quota_reset_at", sa.DateTime(timezone=True), nullable=True)
        )

    op.create_table(
        "pv_download_presets",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("owner_user_id", sa.String(length=100), nullable=True),
        sa.Column("source_ref", sa.Text(), nullable=True),
        sa.Column("count_spec", sa.String(length=40), nullable=True),
        sa.Column("kind", sa.String(length=20), nullable=True),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.String(length=100), nullable=True),
        sa.Column("run_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_pv_download_presets_owner_user_id", "pv_download_presets", ["owner_user_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_pv_download_presets_owner_user_id", table_name="pv_download_presets")
    op.drop_table("pv_download_presets")
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.drop_column("download_quota_reset_at")
        batch.drop_column("download_limit_override")
