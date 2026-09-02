"""PostgreSQL 混合检索使用的独立 Context Chunk Schema。"""

from typing import Final

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)

from creatoros.domain.models import utc_now

# 首版固定使用 1536 维向量；更换维度必须通过显式迁移和模型版本切换。
CONTEXT_EMBEDDING_DIMENSIONS: Final = 1536

# 使用独立 MetaData，避免早期迁移通过 Base.metadata.create_all 提前创建本表。
context_metadata = MetaData()

# 仅为独立 MetaData 提供外键解析目标；迁移只显式创建 context_chunks。
_workspaces = Table(
    "workspaces",
    context_metadata,
    Column("id", String(64), primary_key=True),
)

# Context Chunk 保存可检索正文、预分词 FTS 文档、来源与嵌入版本。
context_chunks = Table(
    "context_chunks",
    context_metadata,
    Column("id", String(64), primary_key=True),
    Column("workspace_id", ForeignKey("workspaces.id"), nullable=False, index=True),
    Column("content", Text, nullable=False),
    Column("search_document", Text, nullable=False),
    Column("token_count", Integer, nullable=False),
    Column("source_kind", String(64), nullable=False),
    Column("source_id", String(500), nullable=False),
    Column("source_locator", String(1000), nullable=True),
    Column("source_version", String(128), nullable=False, default=""),
    Column("chunk_index", Integer, nullable=False, default=0),
    Column("observed_at", DateTime(timezone=True), nullable=False, index=True),
    Column("priority", Integer, nullable=False),
    Column("ttl_seconds", Integer, nullable=True),
    Column("embedding_provider", String(64), nullable=False),
    Column("embedding_model", String(255), nullable=False),
    Column(
        "embedding",
        VECTOR(CONTEXT_EMBEDDING_DIMENSIONS),
        nullable=False,
    ),
    Column("metadata_json", JSON, nullable=False, default=dict),
    Column("indexed_at", DateTime(timezone=True), nullable=False, default=utc_now),
    UniqueConstraint(
        "workspace_id",
        "source_kind",
        "source_id",
        "source_version",
        "chunk_index",
        name="uq_context_chunk_source_version",
    ),
    CheckConstraint("token_count > 0", name="ck_context_chunk_token_count"),
    CheckConstraint("chunk_index >= 0", name="ck_context_chunk_index"),
    CheckConstraint(
        "ttl_seconds IS NULL OR ttl_seconds > 0",
        name="ck_context_chunk_ttl",
    ),
    CheckConstraint(
        "priority BETWEEN 0 AND 100",
        name="ck_context_chunk_priority",
    ),
)
