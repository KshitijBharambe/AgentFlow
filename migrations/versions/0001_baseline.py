"""baseline schema

Revision ID: 0001_baseline
Revises:
Create Date: 2026-04-26
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.config import get_settings

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "api_keys",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("scopes", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_api_keys_user_id", "api_keys", ["user_id"])

    op.create_table(
        "sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_sessions_user_id", "sessions", ["user_id"])

    op.create_table(
        "tasks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="queued"),
        sa.Column("task_class", sa.String(64), nullable=False),
        sa.Column("input", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("output", postgresql.JSONB, nullable=True),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("idempotency_key", sa.String(128), nullable=True),
        sa.Column("cancel_requested", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("memory_disabled", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("attempts", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_tasks_session_id", "tasks", ["session_id"])
    op.create_index("ix_tasks_user_id", "tasks", ["user_id"])
    op.create_index("ix_tasks_status", "tasks", ["status"])
    op.create_index("ix_tasks_session_created", "tasks", ["session_id", "created_at"])
    op.create_index(
        "ix_tasks_user_idempotency_uniq",
        "tasks",
        ["user_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    op.create_table(
        "task_events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("task_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event", sa.String(64), nullable=False),
        sa.Column("data", postgresql.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_task_events_task_id", "task_events", ["task_id"])
    op.create_index("ix_task_events_created_at", "task_events", ["created_at"])

    op.create_table(
        "tool_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("task_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("server", sa.String(128), nullable=False),
        sa.Column("tool", sa.String(128), nullable=False),
        sa.Column("agent_role", sa.String(32), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("output_hash", sa.String(64), nullable=True),
        sa.Column("latency_ms", sa.Integer, nullable=False),
        sa.Column("retry_count", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_tool_runs_task_id", "tool_runs", ["task_id"])
    op.create_index("ix_tool_runs_created_at", "tool_runs", ["created_at"])

    op.create_table(
        "structured_memories",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("namespace", sa.String(64), nullable=False),
        sa.Column("key", sa.String(256), nullable=False),
        sa.Column("value", postgresql.JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_struct_user_id", "structured_memories", ["user_id"])
    op.create_index("ix_struct_session_id", "structured_memories", ["session_id"])
    op.create_index("ix_struct_namespace", "structured_memories", ["namespace"])
    op.create_index(
        "ix_struct_user_ns_key",
        "structured_memories",
        ["user_id", "namespace", "key"],
        unique=True,
    )

    embedding_dim = get_settings().memory.embedding_dim
    hnsw_m = get_settings().memory.hnsw_m
    hnsw_ef = get_settings().memory.hnsw_ef_construction
    op.execute(
        f"""
        CREATE TABLE semantic_memories (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id VARCHAR(128) NOT NULL,
            session_id UUID NULL,
            content TEXT NOT NULL,
            embedding vector({embedding_dim}) NULL,
            metadata_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            score DOUBLE PRECISION NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            expires_at TIMESTAMPTZ NULL
        )
        """
    )
    op.create_index("ix_sem_user_id", "semantic_memories", ["user_id"])
    op.create_index("ix_sem_session_id", "semantic_memories", ["session_id"])
    op.create_index("ix_sem_created_at", "semantic_memories", ["created_at"])
    op.create_index("ix_sem_expires_at", "semantic_memories", ["expires_at"])
    op.execute(
        f"""
        CREATE INDEX ix_sem_embedding_hnsw
        ON semantic_memories
        USING hnsw (embedding vector_cosine_ops)
        WITH (m = {hnsw_m}, ef_construction = {hnsw_ef})
        """
    )

    op.create_table(
        "checkpoint_metadata",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("note", sa.String(256), nullable=False, server_default="reserved"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("checkpoint_metadata")
    op.execute("DROP INDEX IF EXISTS ix_sem_embedding_hnsw")
    op.drop_index("ix_sem_expires_at", table_name="semantic_memories")
    op.drop_index("ix_sem_created_at", table_name="semantic_memories")
    op.drop_index("ix_sem_session_id", table_name="semantic_memories")
    op.drop_index("ix_sem_user_id", table_name="semantic_memories")
    op.drop_table("semantic_memories")
    op.drop_index("ix_struct_user_ns_key", table_name="structured_memories")
    op.drop_index("ix_struct_namespace", table_name="structured_memories")
    op.drop_index("ix_struct_session_id", table_name="structured_memories")
    op.drop_index("ix_struct_user_id", table_name="structured_memories")
    op.drop_table("structured_memories")
    op.drop_index("ix_tool_runs_created_at", table_name="tool_runs")
    op.drop_index("ix_tool_runs_task_id", table_name="tool_runs")
    op.drop_table("tool_runs")
    op.drop_index("ix_task_events_created_at", table_name="task_events")
    op.drop_index("ix_task_events_task_id", table_name="task_events")
    op.drop_table("task_events")
    op.drop_index("ix_tasks_user_idempotency_uniq", table_name="tasks")
    op.drop_index("ix_tasks_session_created", table_name="tasks")
    op.drop_index("ix_tasks_status", table_name="tasks")
    op.drop_index("ix_tasks_user_id", table_name="tasks")
    op.drop_index("ix_tasks_session_id", table_name="tasks")
    op.drop_table("tasks")
    op.drop_index("ix_sessions_user_id", table_name="sessions")
    op.drop_table("sessions")
    op.drop_index("ix_api_keys_user_id", table_name="api_keys")
    op.drop_table("api_keys")
