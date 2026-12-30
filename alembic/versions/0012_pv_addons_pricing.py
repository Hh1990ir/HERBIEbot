"""PV per-user add-ons + editable subscription rates (Section 2).

Additive only (no existing table/row is touched):

* ``private_chat_contacts`` gains four nullable per-user add-on toggles
  (``addon_topic_search``, ``addon_repo_post``, ``addon_caption``,
  ``addon_repo_target``) — NULL means "inherit the plan default" — and a nullable
  ``billing_mode`` (``plan`` or ``tokens``).
* New singleton table ``subscription_settings`` holding the admin-editable token
  price list (``token_prices``), optional add-on prices (``addon_prices``) and the
  system default billing mode.

SQLite + PostgreSQL compatible.

Revision ID: 0012_pv_addons_pricing
Revises: 0011_pv_tokens
"""

from alembic import op
import sqlalchemy as sa

revision = "0012_pv_addons_pricing"
down_revision = "0011_pv_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.add_column(sa.Column("addon_topic_search", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("addon_repo_post", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("addon_caption", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("addon_repo_target", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("billing_mode", sa.String(length=20), nullable=True))

    op.create_table(
        "subscription_settings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("token_prices", sa.JSON(), nullable=False),
        sa.Column("addon_prices", sa.JSON(), nullable=False),
        sa.Column(
            "default_billing_mode",
            sa.String(length=20),
            nullable=False,
            server_default="plan",
        ),
        sa.Column("updated_by", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("subscription_settings")
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.drop_column("billing_mode")
        batch.drop_column("addon_repo_target")
        batch.drop_column("addon_caption")
        batch.drop_column("addon_repo_post")
        batch.drop_column("addon_topic_search")
