"""PV token/credit system (item 6) — additive columns only.

Additive only (no existing table/row is touched):

* ``private_chat_contacts`` gains ``token_balance`` (nullable float; NULL = use
  the plan's monthly token grant, other values are the admin-set/remaining
  decimal balance) and ``token_reset_at`` (nullable; a new month after this
  timestamp restores the plan grant, so an admin "reset" also works).
* ``pv_download_items`` gains ``token_cost`` (float, the tokens this item costs,
  computed when it is queued) and ``tokens_charged`` (bool, so the cost is
  deducted only once — after a real bridge ``ok=true`` confirms the send).

SQLite + PostgreSQL compatible.

Revision ID: 0011_pv_tokens
Revises: 0010_pv_limits_presets
"""

from alembic import op
import sqlalchemy as sa

revision = "0011_pv_tokens"
down_revision = "0010_pv_limits_presets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.add_column(sa.Column("token_balance", sa.Float(), nullable=True))
        batch.add_column(
            sa.Column("token_reset_at", sa.DateTime(timezone=True), nullable=True)
        )

    with op.batch_alter_table("pv_download_items") as batch:
        batch.add_column(
            sa.Column("token_cost", sa.Float(), nullable=False, server_default="0")
        )
        batch.add_column(
            sa.Column(
                "tokens_charged", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("pv_download_items") as batch:
        batch.drop_column("tokens_charged")
        batch.drop_column("token_cost")
    with op.batch_alter_table("private_chat_contacts") as batch:
        batch.drop_column("token_reset_at")
        batch.drop_column("token_balance")
