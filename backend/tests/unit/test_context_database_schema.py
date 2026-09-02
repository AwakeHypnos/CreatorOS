"""Context Chunk 混合检索 Schema 测试。"""

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import CheckConstraint, UniqueConstraint, create_engine, inspect

from creatoros.infrastructure.context_database import (
    CONTEXT_EMBEDDING_DIMENSIONS,
    context_chunks,
    context_metadata,
)


def test_context_chunk_schema_records_tenant_source_and_embedding_versions() -> None:
    """检索表必须携带租户、来源、Token、TTL 和嵌入版本字段。"""

    required_columns = {
        "workspace_id",
        "content",
        "search_document",
        "token_count",
        "source_kind",
        "source_id",
        "source_locator",
        "source_version",
        "chunk_index",
        "observed_at",
        "priority",
        "ttl_seconds",
        "embedding_provider",
        "embedding_model",
        "embedding",
        "metadata_json",
        "indexed_at",
    }

    assert required_columns <= set(context_chunks.columns.keys())
    embedding_type = context_chunks.c.embedding.type
    assert isinstance(embedding_type, VECTOR)
    assert embedding_type.dim == CONTEXT_EMBEDDING_DIMENSIONS == 1536


def test_context_chunk_schema_declares_source_and_value_constraints() -> None:
    """来源版本唯一性和关键数值边界必须由数据库约束保护。"""

    constraint_names = {constraint.name for constraint in context_chunks.constraints}

    assert "uq_context_chunk_source_version" in constraint_names
    assert "ck_context_chunk_token_count" in constraint_names
    assert "ck_context_chunk_index" in constraint_names
    assert "ck_context_chunk_ttl" in constraint_names
    assert "ck_context_chunk_priority" in constraint_names
    assert any(
        isinstance(constraint, UniqueConstraint) for constraint in context_chunks.constraints
    )
    assert (
        sum(isinstance(constraint, CheckConstraint) for constraint in context_chunks.constraints)
        == 4
    )


def test_context_chunk_schema_can_be_created_for_sqlite_contract_tests() -> None:
    """SQLite 测试环境必须能创建同名结构，但不模拟 PostgreSQL 排名算子。"""

    engine = create_engine("sqlite://")

    context_metadata.create_all(engine)

    assert inspect(engine).has_table("context_chunks")
