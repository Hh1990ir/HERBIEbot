"""Rules storage, history, and structured operation log fields.

Additive migration; preserves all existing rows and the seven-permission lock
JSON untouched.  Group rules are stored independently from group bio/about.
"""

from alembic import op
import sqlalchemy as sa

revision = "0003_rules_ops"
down_revision = "0002_assistant"
branch_labels = None
depends_on = None

_NOW = sa.text("CURRENT_TIMESTAMP")


def upgrade() -> None:
    op.create_table(
        "group_rules",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("group_id", sa.String(length=36), nullable=False),
        sa.Column("content", sa.Text(), nullable=False, server_default=""),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("message_id", sa.String(length=100), nullable=True),
        sa.Column("message_link", sa.String(length=500), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="saved"),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("group_id", name="uq_group_rules_group_id"),
    )
    op.create_index(op.f("ix_group_rules_group_id"), "group_rules", ["group_id"])

    op.create_table(
        "group_rule_versions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("group_id", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("content", sa.Text(), nullable=False, server_default=""),
        sa.Column("change", sa.String(length=30), nullable=False, server_default="save"),
        sa.Column("actor", sa.String(length=100), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("message_id", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_group_rule_versions_group_id"), "group_rule_versions", ["group_id"])
    op.create_index(op.f("ix_group_rule_versions_version"), "group_rule_versions", ["version"])

    with op.batch_alter_table("activity_logs") as batch:
        batch.add_column(sa.Column("platform", sa.String(length=30), nullable=False, server_default="eitaa"))
        batch.add_column(sa.Column("feature", sa.String(length=60), nullable=False, server_default="system"))
        batch.add_column(sa.Column("operation", sa.String(length=80), nullable=True))
        batch.add_column(sa.Column("status", sa.String(length=24), nullable=False, server_default="success"))
        batch.add_column(sa.Column("correlation_id", sa.String(length=100), nullable=True))
        batch.add_column(sa.Column("provider", sa.String(length=60), nullable=True))
        batch.add_column(sa.Column("duration_ms", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("error_code", sa.String(length=80), nullable=True))
    op.create_index(op.f("ix_activity_logs_status"), "activity_logs", ["status"])
    op.create_index(op.f("ix_activity_logs_correlation_id"), "activity_logs", ["correlation_id"])
    op.create_index(op.f("ix_activity_logs_feature"), "activity_logs", ["feature"])
    op.create_index(op.f("ix_activity_logs_created_at"), "activity_logs", ["created_at"])


def downgrade() -> None:
    op.drop_index(op.f("ix_activity_logs_created_at"), table_name="activity_logs")
    op.drop_index(op.f("ix_activity_logs_feature"), table_name="activity_logs")
    op.drop_index(op.f("ix_activity_logs_correlation_id"), table_name="activity_logs")
    op.drop_index(op.f("ix_activity_logs_status"), table_name="activity_logs")
    with op.batch_alter_table("activity_logs") as batch:
        batch.drop_column("error_code")
        batch.drop_column("duration_ms")
        batch.drop_column("provider")
        batch.drop_column("correlation_id")
        batch.drop_column("status")
        batch.drop_column("operation")
        batch.drop_column("feature")
        batch.drop_column("platform")
    op.drop_index(op.f("ix_group_rule_versions_version"), table_name="group_rule_versions")
    op.drop_index(op.f("ix_group_rule_versions_group_id"), table_name="group_rule_versions")
    op.drop_table("group_rule_versions")
    op.drop_index(op.f("ix_group_rules_group_id"), table_name="group_rules")
    op.drop_table("group_rules")
