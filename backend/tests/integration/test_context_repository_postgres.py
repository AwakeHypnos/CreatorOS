"""真实 PostgreSQL FTS + pgvector 混合检索集成测试。"""

import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from creatoros.application.context_retrieval import EmbeddingResult, HybridSearchRequest
from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPriority,
    ContextSource,
    ContextSourceKind,
)
from creatoros.infrastructure.context_database import CONTEXT_EMBEDDING_DIMENSIONS
from creatoros.infrastructure.context_repository import (
    PostgreSQLContextSearchRepository,
)
from creatoros.infrastructure.database import WorkspaceModel

POSTGRES_TEST_URL = os.getenv("CREATOROS_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="需要 CREATOROS_TEST_POSTGRES_URL 指向已迁移的 PostgreSQL 测试库",
)


def _embedding(first: float, second: float = 0.0) -> EmbeddingResult:
    """创建非零 1536 维测试向量。"""

    values = [0.0] * CONTEXT_EMBEDDING_DIMENSIONS
    values[0] = first
    values[1] = second
    return EmbeddingResult(
        values=tuple(values),
        provider="fixture",
        model="fixture-embedding-v1",
    )


def _item(
    item_id: str,
    workspace_id: str,
    content: str,
    source_id: str,
) -> ContextItem:
    """创建可由真实 PostgreSQL 排名的上下文。"""

    now = datetime(2026, 9, 3, 2, 0, tzinfo=UTC)
    return ContextItem(
        id=item_id,
        workspace_id=workspace_id,
        content=content,
        token_count=20,
        source=ContextSource(
            kind=ContextSourceKind.EVIDENCE,
            source_id=source_id,
            version="1",
            observed_at=now,
        ),
        priority=ContextPriority.HIGH,
        ttl_seconds=300,
        injection_reason=ContextInjectionReason.USER_SELECTED,
        retrieved_at=now,
    )


def test_postgres_hybrid_search_ranks_dual_match_and_isolates_tenant() -> None:
    """真实 PostgreSQL 必须把双路命中置前且不返回其他工作空间。"""

    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL)
    if not inspect(engine).has_table("context_chunks"):
        pytest.skip("PostgreSQL 测试库尚未执行 alembic upgrade head")
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    suffix = uuid4().hex
    workspace_id = f"pg-test-{suffix}"
    foreign_workspace_id = f"pg-foreign-{suffix}"
    session.add_all(
        [
            WorkspaceModel(id=workspace_id, name=workspace_id),
            WorkspaceModel(id=foreign_workspace_id, name=foreign_workspace_id),
        ]
    )
    session.commit()
    repository = PostgreSQLContextSearchRepository(session, workspace_id)
    repository.upsert(
        _item(f"dual-{suffix}", workspace_id, "Agent Runtime checkpoint", "dual"),
        _embedding(1.0),
    )
    repository.upsert(
        _item(
            f"semantic-{suffix}",
            workspace_id,
            "durable execution recovery",
            "semantic",
        ),
        _embedding(0.9, 0.1),
    )
    repository.upsert(
        _item(f"keyword-{suffix}", workspace_id, "Agent Runtime guide", "keyword"),
        _embedding(0.0, 1.0),
    )
    foreign_repository = PostgreSQLContextSearchRepository(
        session,
        foreign_workspace_id,
    )
    foreign_repository.upsert(
        _item(
            f"foreign-{suffix}",
            foreign_workspace_id,
            "Agent Runtime checkpoint",
            "foreign",
        ),
        _embedding(1.0),
    )

    results = repository.hybrid_search(
        HybridSearchRequest(
            workspace_id=workspace_id,
            query_text="Agent Runtime",
            limit=3,
            candidate_pool=10,
            retrieved_at=datetime(2026, 9, 3, 2, 1, tzinfo=UTC),
        ),
        _embedding(1.0),
    )

    assert results[0].item.id == f"dual-{suffix}"
    assert results[0].keyword_rank is not None
    assert results[0].semantic_rank is not None
    assert {result.item.workspace_id for result in results} == {workspace_id}
    assert f"foreign-{suffix}" not in {result.item.id for result in results}
    session.close()
    transaction.rollback()
    connection.close()
    engine.dispose()
