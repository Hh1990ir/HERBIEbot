"""Additive Part 01-10 runtime schema.

Creates dedup/security/cleanup/content/cache tables and adds optional columns
to member_events, scheduled_actions, image_generations, audio_generations,
word_filters, moderation_logs and members.  No existing table is rebuilt and
no existing rows are dropped or modified.

SQLite + PostgreSQL compatible.
"""

from alembic import op
import sqlalchemy as sa

revision = "0005_part10_runtime"
down_revision = "0004_dashboard_auth"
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
    # --- new tables -----------------------------------------------------
    op.create_table(
        "processed_events",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("group_id", _UUID, nullable=True),
        sa.Column("event_key", sa.String(length=200), nullable=False),
        sa.Column("event_type", sa.String(length=60), nullable=False, server_default="event"),
        sa.Column("result", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("occurred_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_processed_events_group_id"), "processed_events", ["group_id"])
    op.create_index(op.f("ix_processed_events_event_key"), "processed_events", ["event_key"])

    op.create_table(
        "security_violations",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("group_id", _UUID, nullable=False),
        sa.Column("user_id", sa.String(length=100), nullable=True),
        sa.Column("username", sa.String(length=255), nullable=True),
        sa.Column("violation_type", sa.String(length=60), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=40), nullable=False, server_default="observe"),
        sa.Column("duration_minutes", sa.Integer(), nullable=True),
        sa.Column("result", sa.String(length=24), nullable=False, server_default="success"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("occurred_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_security_violations_group_id"), "security_violations", ["group_id"])
    op.create_index(op.f("ix_security_violations_user_id"), "security_violations", ["user_id"])
    op.create_index(
        op.f("ix_security_violations_violation_type"), "security_violations", ["violation_type"]
    )
    op.create_index(
        op.f("ix_security_violations_occurred_at"), "security_violations", ["occurred_at"]
    )

    op.create_table(
        "cleanup_reports",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("group_id", _UUID, nullable=False),
        sa.Column("category", sa.String(length=60), nullable=False, server_default="all"),
        sa.Column("range_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("range_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scanned", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deleted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="completed"),
        sa.Column("actor_user_id", sa.String(length=100), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False, server_default="{}"),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_cleanup_reports_group_id"), "cleanup_reports", ["group_id"])

    op.create_table(
        "content_items",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("type", sa.String(length=30), nullable=False),
        sa.Column("topic", sa.String(length=60), nullable=False, server_default="general"),
        sa.Column("category", sa.String(length=60), nullable=False, server_default="general"),
        sa.Column("style", sa.String(length=60), nullable=False, server_default="general"),
        sa.Column("poet", sa.String(length=120), nullable=True),
        sa.Column("language", sa.String(length=10), nullable=False, server_default="fa"),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=500), nullable=True),
        sa.Column("edition", sa.String(length=255), nullable=True),
        sa.Column("license", sa.String(length=255), nullable=True),
        sa.Column("ai_generated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("fingerprint", sa.String(length=64), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_stamp_columns(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_content_items_type"), "content_items", ["type"])
    op.create_index(op.f("ix_content_items_topic"), "content_items", ["topic"])
    op.create_index(op.f("ix_content_items_category"), "content_items", ["category"])
    op.create_index(op.f("ix_content_items_fingerprint"), "content_items", ["fingerprint"])

    op.create_table(
        "content_usages",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("group_id", _UUID, nullable=False),
        sa.Column("content_id", _UUID, nullable=False),
        sa.Column("content_type", sa.String(length=30), nullable=False),
        sa.Column("topic", sa.String(length=60), nullable=True),
        sa.Column("style", sa.String(length=60), nullable=True),
        sa.Column("user_id", sa.String(length=100), nullable=True),
        sa.Column("used_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        *_stamp_columns(),
        sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["content_id"], ["content_items.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_content_usages_group_id"), "content_usages", ["group_id"])
    op.create_index(op.f("ix_content_usages_content_id"), "content_usages", ["content_id"])
    op.create_index(op.f("ix_content_usages_content_type"), "content_usages", ["content_type"])
    op.create_index(op.f("ix_content_usages_used_at"), "content_usages", ["used_at"])

    op.create_table(
        "service_cache",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("namespace", sa.String(length=60), nullable=False),
        sa.Column("cache_key", sa.String(length=255), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("provider", sa.String(length=60), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        *_stamp_columns(),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("namespace", "cache_key", name="uq_service_cache_key"),
    )
    op.create_index(op.f("ix_service_cache_namespace"), "service_cache", ["namespace"])
    op.create_index(op.f("ix_service_cache_cache_key"), "service_cache", ["cache_key"])
    op.create_index(op.f("ix_service_cache_expires_at"), "service_cache", ["expires_at"])

    # --- additive column extensions -------------------------------------
    with op.batch_alter_table("member_events") as batch:
        batch.add_column(sa.Column("event_key", sa.String(length=120), nullable=True))
        batch.add_column(sa.Column("source", sa.String(length=40), nullable=False, server_default="webhook"))
        batch.add_column(sa.Column("actor_user_id", sa.String(length=100), nullable=True))
        batch.add_column(sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=True))

    with op.batch_alter_table("scheduled_actions") as batch:
        batch.add_column(sa.Column("name", sa.String(length=120), nullable=True))
        batch.add_column(sa.Column("description", sa.Text(), nullable=True))
        batch.add_column(sa.Column("recurrence", sa.String(length=30), nullable=False, server_default="once"))
        batch.add_column(sa.Column("days_of_week", sa.JSON(), nullable=False, server_default="[]"))
        batch.add_column(sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()))
        batch.add_column(sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("last_error", sa.Text(), nullable=True))

    with op.batch_alter_table("image_generations") as batch:
        batch.add_column(sa.Column("file_path", sa.String(length=500), nullable=True))
        batch.add_column(sa.Column("file_size", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("checksum_sha256", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("delivery_status", sa.String(length=24), nullable=False, server_default="pending"))
        batch.add_column(sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True))

    with op.batch_alter_table("audio_generations") as batch:
        batch.add_column(sa.Column("file_path", sa.String(length=500), nullable=True))
        batch.add_column(sa.Column("checksum_sha256", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("delivery_status", sa.String(length=24), nullable=False, server_default="pending"))
        batch.add_column(sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True))

    with op.batch_alter_table("word_filters") as batch:
        batch.add_column(sa.Column("phrases", sa.JSON(), nullable=False, server_default="[]"))
        batch.add_column(sa.Column("mute_minutes", sa.Integer(), nullable=True))

    with op.batch_alter_table("moderation_logs") as batch:
        batch.add_column(sa.Column("status", sa.String(length=24), nullable=False, server_default="success"))
        batch.add_column(sa.Column("result", sa.JSON(), nullable=False, server_default="{}"))
        batch.add_column(sa.Column("error", sa.Text(), nullable=True))
        batch.add_column(sa.Column("platform", sa.String(length=30), nullable=False, server_default="eitaa"))
        batch.add_column(sa.Column("username", sa.String(length=255), nullable=True))

    with op.batch_alter_table("members") as batch:
        batch.add_column(sa.Column("left_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("members") as batch:
        batch.drop_column("last_seen_at")
        batch.drop_column("left_at")
    with op.batch_alter_table("moderation_logs") as batch:
        batch.drop_column("username")
        batch.drop_column("platform")
        batch.drop_column("error")
        batch.drop_column("result")
        batch.drop_column("status")
    with op.batch_alter_table("word_filters") as batch:
        batch.drop_column("mute_minutes")
        batch.drop_column("phrases")
    with op.batch_alter_table("audio_generations") as batch:
        batch.drop_column("delivered_at")
        batch.drop_column("delivery_status")
        batch.drop_column("checksum_sha256")
        batch.drop_column("file_path")
    with op.batch_alter_table("image_generations") as batch:
        batch.drop_column("delivered_at")
        batch.drop_column("delivery_status")
        batch.drop_column("checksum_sha256")
        batch.drop_column("file_size")
        batch.drop_column("file_path")
    with op.batch_alter_table("scheduled_actions") as batch:
        batch.drop_column("last_error")
        batch.drop_column("last_run_at")
        batch.drop_column("attempts")
        batch.drop_column("lease_until")
        batch.drop_column("enabled")
        batch.drop_column("days_of_week")
        batch.drop_column("recurrence")
        batch.drop_column("description")
        batch.drop_column("name")
    with op.batch_alter_table("member_events") as batch:
        batch.drop_column("occurred_at")
        batch.drop_column("actor_user_id")
        batch.drop_column("source")
        batch.drop_column("event_key")
    op.drop_table("service_cache")
    op.drop_table("content_usages")
    op.drop_table("content_items")
    op.drop_table("cleanup_reports")
    op.drop_table("security_violations")
    op.drop_table("processed_events")
