"""Semantic memory: pgvector HNSW search + insert."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from app.config import get_settings
from app.observability.logging import get_logger
from app.orchestrator.state import MemoryHit

log = get_logger(__name__)


async def embed(text: str) -> list[float] | None:
    """Return embedding vector, or None if OpenAI key is absent."""
    import os

    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        return None

    try:
        from langchain_openai import OpenAIEmbeddings

        cfg = get_settings()
        embedder = OpenAIEmbeddings(model=cfg.memory.embedding_model, openai_api_key=api_key)
        return await embedder.aembed_query(text)
    except Exception:
        log.exception("semantic.embed_failed")
        return None


async def search(
    user_id: str,
    query_text: str,
    k: int = 5,
    session_id: uuid.UUID | None = None,
) -> list[MemoryHit]:
    """Vector similarity search over semantic_memories. Returns [] if embeddings unavailable."""
    vector = await embed(query_text)
    if vector is None:
        return []

    try:
        from sqlalchemy import text
        from app.db import session_factory

        dim = len(vector)
        vec_literal = "[" + ",".join(str(v) for v in vector) + "]"
        filter_clause = "WHERE sm.user_id = :user_id"
        params: dict[str, Any] = {"user_id": user_id, "k": k}
        if session_id is not None:
            filter_clause += " AND sm.session_id = :session_id"
            params["session_id"] = str(session_id)

        sql = text(
            f"""
            SELECT sm.id, sm.content, sm.metadata_json,
                   1 - (sm.embedding <=> '{vec_literal}') AS score
            FROM semantic_memories sm
            {filter_clause}
              AND sm.embedding IS NOT NULL
              AND (sm.expires_at IS NULL OR sm.expires_at > NOW())
            ORDER BY sm.embedding <=> '{vec_literal}'
            LIMIT :k
            """
        )
        async with session_factory()() as s:
            rows = (await s.execute(sql, params)).fetchall()

        return [
            MemoryHit(
                id=uuid.UUID(str(row.id)),
                content=row.content,
                score=float(row.score),
                source="semantic",
                metadata=row.metadata_json or {},
            )
            for row in rows
        ]
    except Exception:
        log.exception("semantic.search_failed")
        return []


async def insert(
    user_id: str,
    content: str,
    metadata: dict[str, Any] | None = None,
    session_id: uuid.UUID | None = None,
    expires_at: datetime | None = None,
) -> None:
    """Embed + insert into semantic_memories. No-op if embedding unavailable."""
    vector = await embed(content)

    from sqlalchemy import text
    from app.db import session_factory

    if vector is not None:
        vec_literal = "[" + ",".join(str(v) for v in vector) + "]"
        embedding_expr = f"'{vec_literal}'"
    else:
        embedding_expr = "NULL"

    meta = metadata or {}
    sql = text(
        f"""
        INSERT INTO semantic_memories (user_id, session_id, content, embedding, metadata_json, expires_at)
        VALUES (:user_id, :session_id, :content, {embedding_expr}::vector, :meta::jsonb, :expires_at)
        """
    )
    import json

    async with session_factory()() as s, s.begin():
        await s.execute(
            sql,
            {
                "user_id": user_id,
                "session_id": str(session_id) if session_id else None,
                "content": content,
                "meta": json.dumps(meta),
                "expires_at": expires_at,
            },
        )
