"""Additive subscription-plan columns for group management + PV/downloader.

Adds a nullable ``subscription_plan`` string to:

* ``group_configs`` (per group/channel plan: bronze|silver|gold),
* ``private_chat_contacts`` (per PV user plan: free|bronze|silver|gold).

A NULL value means "unset" and resolves to the configured default plan at
runtime (``SUBSCRIPTION_DEFAULT_GROUP_PLAN`` / ``SUBSCRIPTION_DEFAULT_PV_PLAN``)
so existing rows keep their current behaviour.  No table is dropped and no row
is modified.  SQLite + PostgreSQL compatible.

Revision ID: 0009_subscriptions
Revises: 0008_pv_gate_canned
"""

from alembic import op
import sqlalchemy as sa

revision = "0009_subscriptions"
down_revision = "0008_pv_gate_canned"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("group_configs") as batch:
        batch.add_column(sa.Column("subscription_plan", sa.String(length=20), nullable=True))
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.add_column(sa.Column("subscription_plan", sa.String(length=20), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("group_configs") as batch:
        batch.drop_column("subscription_plan")
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.drop_column("subscription_plan")
