"""Assistant upgrade: memory, schedules, media history, logs, filter categories.

Additive migration (SQLite + PostgreSQL compatible); no existing rows are
destroyed.
"""

from alembic import op
import sqlalchemy as sa

revision = "0002_assistant"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

_NOW = sa.text("CURRENT_TIMESTAMP")


def _stamp_columns():
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
    ]


def _uuid_pk():
    return sa.Column("id", sa.String(length=36), nullable=False)


def upgrade() -> None:
    with op.batch_alter_table("group_configs") as batch:
        batch.add_column(
            sa.Column("feature_settings", sa.JSON(), nullable=False, server_default="{}")
        )

    with op.batch_alter_table("auto_replies") as batch:
        batch.add_column(sa.Column("delay_seconds", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(
            sa.Column("reply_to_original", sa.Boolean(), nullable=False, server_default=sa.true())
        )

    with op.batch_alter_table("word_filters") as batch:
        batch.add_column(sa.Column("category", sa.String(length=30), nullable=False, server_default="other"))

    with op.batch_alter_table("restrictions") as batch:
        batch.add_column(sa.Column("lifted_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("lift_reason", sa.Text(), nullable=True))

    op.create_table(
        "group_memories",
        _uuid_pk(),
        sa.Column("group_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("category", sa.String(length=40), nullable=False, server_default="note"),
        sa.Column("source", sa.String(length=40), nullable=False, server_default="chat"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_group_memories_group_id"), "group_memories", ["group_id"])
    op.create_index(op.f("ix_group_memories_user_id"), "group_memories", ["user_id"])

    op.create_table(
        "scheduled_actions",
        _uuid_pk(),
        sa.Column("group_id", sa.String(length=36), nullable=False),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False, server_default="Asia/Tehran"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column("created_by", sa.String(length=100), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("error", sa.Text(), nullable=True),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_scheduled_actions_group_id"), "scheduled_actions", ["group_id"])
    op.create_index(op.f("ix_scheduled_actions_run_at"), "scheduled_actions", ["run_at"])
    op.create_index(op.f("ix_scheduled_actions_status"), "scheduled_actions", ["status"])

    op.create_table(
        "image_generations",
        _uuid_pk(),
        sa.Column("group_id", sa.String(length=36), nullable=True),
        sa.Column("user_id", sa.String(length=100), nullable=True),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("caption", sa.Text(), nullable=True),
        sa.Column("provider", sa.String(length=60), nullable=False, server_default="nvidia"),
        sa.Column("model", sa.String(length=160), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("message_id", sa.String(length=100), nullable=True),
        sa.Column("mime", sa.String(length=60), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=False, server_default="{}"),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_image_generations_group_id"), "image_generations", ["group_id"])

    op.create_table(
        "audio_generations",
        _uuid_pk(),
        sa.Column("group_id", sa.String(length=36), nullable=True),
        sa.Column("user_id", sa.String(length=100), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("provider", sa.String(length=60), nullable=False, server_default="google_translate"),
        sa.Column("voice", sa.String(length=120), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("file_name", sa.String(length=255), nullable=True),
        sa.Column("mime", sa.String(length=60), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("message_id", sa.String(length=100), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=False, server_default="{}"),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_audio_generations_group_id"), "audio_generations", ["group_id"])

    op.create_table(
        "api_settings",
        _uuid_pk(),
        sa.Column("scope", sa.String(length=40), nullable=False, server_default="global"),
        sa.Column("provider", sa.String(length=60), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("config", sa.JSON(), nullable=False, server_default="{}"),
        *_stamp_columns(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_api_settings_scope"), "api_settings", ["scope"])
    op.create_index(op.f("ix_api_settings_provider"), "api_settings", ["provider"])

    op.create_table(
        "error_logs",
        _uuid_pk(),
        sa.Column("group_id", sa.String(length=36), nullable=True),
        sa.Column("source", sa.String(length=80), nullable=False, server_default="app"),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("context", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("resolved", sa.Boolean(), nullable=False, server_default=sa.false()),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_error_logs_group_id"), "error_logs", ["group_id"])

    op.create_table(
        "activity_logs",
        _uuid_pk(),
        sa.Column("group_id", sa.String(length=36), nullable=True),
        sa.Column("user_id", sa.String(length=100), nullable=True),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("source", sa.String(length=40), nullable=False, server_default="system"),
        sa.Column("detail", sa.JSON(), nullable=False, server_default="{}"),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_activity_logs_group_id"), "activity_logs", ["group_id"])
    op.create_index(op.f("ix_activity_logs_action"), "activity_logs", ["action"])

    op.create_table(
        "member_events",
        _uuid_pk(),
        sa.Column("group_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("event", sa.String(length=40), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False, server_default="{}"),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_member_events_group_id"), "member_events", ["group_id"])
    op.create_index(op.f("ix_member_events_user_id"), "member_events", ["user_id"])


def downgrade() -> None:
    op.drop_table("member_events")
    op.drop_table("activity_logs")
    op.drop_table("error_logs")
    op.drop_table("api_settings")
    op.drop_table("audio_generations")
    op.drop_table("image_generations")
    op.drop_table("scheduled_actions")
    op.drop_table("group_memories")
    with op.batch_alter_table("restrictions") as batch:
        batch.drop_column("lift_reason")
        batch.drop_column("lifted_at")
    with op.batch_alter_table("word_filters") as batch:
        batch.drop_column("category")
    with op.batch_alter_table("auto_replies") as batch:
        batch.drop_column("reply_to_original")
        batch.drop_column("delay_seconds")
    with op.batch_alter_table("group_configs") as batch:
        batch.drop_column("feature_settings")
