"""Context Chunk 仓储的 SQLite 写入合同测试。"""

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from creatoros.application.context_retrieval import EmbeddingResult, HybridSearchRequest
from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPriority,
    ContextSource,
    ContextSourceKind,
)
from creatoros.infrastructure.context_database import (
    CONTEXT_EMBEDDING_DIMENSIONS,
    context_chunks,
    context_metadata,
)
from creatoros.infrastructure.context_repository import (
    HYBRID_SEARCH_SQL,
    PostgreSQLContextSearchRepository,
)
from creatoros.infrastructure.database import WorkspaceModel


def _embedding() -> EmbeddingResult:
    """创建与首版 Schema 维度一致的固定向量。"""

    return EmbeddingResult(
        values=(0.01,) * CONTEXT_EMBEDDING_DIMENSIONS,
        provider="fixture",
        model="fixture-embedding-v1",
    )


def _item(content: str = "可恢复 Agent Runtime") -> ContextItem:
    """创建带来源版本的测试上下文。"""

    return ContextItem(
        id="context-1",
        workspace_id="workspace-1",
        content=content,
        token_count=12,
        source=ContextSource(
            kind=ContextSourceKind.EVIDENCE,
            source_id="evidence-1",
            version="1",
            observed_at=datetime(2026, 9, 3, 1, 0, tzinfo=UTC),
        ),
        priority=ContextPriority.HIGH,
        ttl_seconds=300,
        injection_reason=ContextInjectionReason.USER_SELECTED,
        retrieved_at=datetime(2026, 9, 3, 1, 1, tzinfo=UTC),
        metadata={"evidence_type": "fixture"},
    )


def _repository(session_factory) -> PostgreSQLContextSearchRepository:
    """创建独享 SQLite 合同表和租户仓储。"""

    session = session_factory()
    context_metadata.create_all(session.bind, checkfirst=True)
    session.add(WorkspaceModel(id="workspace-1", name="workspace-1"))
    session.commit()
    return PostgreSQLContextSearchRepository(session, "workspace-1")


def test_context_upsert_is_idempotent_by_source_version(session_factory) -> None:
    """同一来源版本和分块序号重放时必须更新而不是重复插入。"""

    repository = _repository(session_factory)

    repository.upsert(_item(), _embedding())
    repository.upsert(_item("可恢复 Agent Runtime checkpoint"), _embedding())

    assert repository.count() == 1
    row = repository.session.execute(select(context_chunks)).mappings().one()
    assert row["content"] == "可恢复 Agent Runtime checkpoint"
    assert row["embedding_model"] == "fixture-embedding-v1"
    assert row["search_document"] == "agent runtime checkpoint 可 恢 复 可恢 恢复"
    assert repository.session.scalar(select(func.count()).select_from(context_chunks)) == 1
    repository.session.close()


def test_context_upsert_rejects_tenant_and_dimension_mismatch(session_factory) -> None:
    """仓储必须拒绝跨租户内容和错误维度向量。"""

    repository = _repository(session_factory)
    foreign = replace(_item(), workspace_id="workspace-2")

    with pytest.raises(ValueError, match="其他工作空间"):
        repository.upsert(foreign, _embedding())
    with pytest.raises(ValueError, match="dimensions"):
        repository.upsert(
            _item(),
            EmbeddingResult(
                values=(0.1, 0.2),
                provider="fixture",
                model="fixture-embedding-v1",
            ),
        )
    repository.session.close()


def test_hybrid_search_refuses_sqlite_ranking_substitution(session_factory) -> None:
    """SQLite 合同环境不能冒充 PostgreSQL FTS 与 pgvector 排名。"""

    repository = _repository(session_factory)
    request = HybridSearchRequest(
        workspace_id="workspace-1",
        query_text="Agent Runtime",
        retrieved_at=datetime(2026, 9, 3, 1, 2, tzinfo=UTC),
    )

    with pytest.raises(RuntimeError, match=r"PostgreSQL FTS \+ pgvector"):
        repository.hybrid_search(request, _embedding())
    repository.session.close()


def test_hybrid_search_sql_keeps_both_rankers_and_tenant_filters() -> None:
    """PostgreSQL 查询必须同时保留 FTS、cosine、RRF 和两路租户过滤。"""

    sql = HYBRID_SEARCH_SQL.text

    assert "websearch_to_tsquery('simple'" in sql
    assert "to_tsvector('simple', c.search_document)" in sql
    assert "c.embedding <=> p.query_embedding" in sql
    assert "FULL OUTER JOIN semantic_candidates" in sql
    assert ":rrf_k + k.keyword_rank" in sql
    assert ":rrf_k + s.semantic_rank" in sql
    assert sql.count("c.workspace_id = :workspace_id") == 2
    assert "c.embedding_provider = :embedding_provider" in sql
    assert "c.embedding_model = :embedding_model" in sql
