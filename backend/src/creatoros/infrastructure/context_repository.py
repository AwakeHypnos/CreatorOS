"""PostgreSQL FTS + pgvector 混合检索仓储。"""

import re
import unicodedata
from datetime import datetime
from typing import Any, cast

from pgvector import Vector
from sqlalchemy import RowMapping, select, text
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from creatoros.application.context_retrieval import (
    EmbeddingResult,
    HybridSearchRequest,
    RetrievedContext,
)
from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPriority,
    ContextSource,
    ContextSourceKind,
)
from creatoros.domain.models import utc_now
from creatoros.infrastructure.context_database import (
    CONTEXT_EMBEDDING_DIMENSIONS,
    context_chunks,
)

# 在 PostgreSQL 内分别排名 FTS 与 cosine 候选，再以 RRF 合并且稳定排序。
HYBRID_SEARCH_SQL = text(
    """
    WITH params AS (
        SELECT
            websearch_to_tsquery('simple', :keyword_query) AS text_query,
            CAST(:query_embedding AS vector(1536)) AS query_embedding
    ),
    keyword_candidates AS (
        SELECT
            c.id,
            ROW_NUMBER() OVER (
                ORDER BY
                    ts_rank_cd(
                        to_tsvector('simple', c.search_document),
                        p.text_query,
                        32
                    ) DESC,
                    c.id
            ) AS keyword_rank
        FROM context_chunks AS c
        CROSS JOIN params AS p
        WHERE c.workspace_id = :workspace_id
          AND to_tsvector('simple', c.search_document) @@ p.text_query
        ORDER BY keyword_rank
        LIMIT :candidate_pool
    ),
    semantic_candidates AS (
        SELECT
            c.id,
            ROW_NUMBER() OVER (
                ORDER BY c.embedding <=> p.query_embedding, c.id
            ) AS semantic_rank
        FROM context_chunks AS c
        CROSS JOIN params AS p
        WHERE c.workspace_id = :workspace_id
          AND c.embedding_provider = :embedding_provider
          AND c.embedding_model = :embedding_model
        ORDER BY semantic_rank
        LIMIT :candidate_pool
    ),
    fused AS (
        SELECT
            COALESCE(k.id, s.id) AS id,
            k.keyword_rank,
            s.semantic_rank,
            COALESCE(
                :keyword_weight / (:rrf_k + k.keyword_rank),
                0.0
            ) + COALESCE(
                :semantic_weight / (:rrf_k + s.semantic_rank),
                0.0
            ) AS score
        FROM keyword_candidates AS k
        FULL OUTER JOIN semantic_candidates AS s ON s.id = k.id
    )
    SELECT
        c.id,
        c.workspace_id,
        c.content,
        c.token_count,
        c.source_kind,
        c.source_id,
        c.source_locator,
        c.source_version,
        c.observed_at,
        c.priority,
        c.ttl_seconds,
        c.metadata_json,
        f.keyword_rank,
        f.semantic_rank,
        f.score
    FROM fused AS f
    JOIN context_chunks AS c ON c.id = f.id
    ORDER BY f.score DESC, c.priority DESC, c.observed_at DESC, c.id
    LIMIT :candidate_pool
    """
)


class PostgreSQLContextSearchRepository:
    """保存 Context Chunk，并执行租户隔离的 PostgreSQL 混合检索。"""

    def __init__(self, session: Session, workspace_id: str) -> None:
        """注入数据库会话和服务端确定的工作空间。"""

        if not workspace_id.strip():
            raise ValueError("workspace_id 不能为空")
        self.session = session
        self.workspace_id = workspace_id

    def upsert(
        self,
        item: ContextItem,
        embedding: EmbeddingResult,
        *,
        chunk_index: int = 0,
        indexed_at: datetime | None = None,
    ) -> None:
        """按来源版本和分块序号幂等写入可检索上下文。"""

        if item.workspace_id != self.workspace_id:
            raise ValueError("不能写入其他工作空间的上下文")
        if embedding.dimensions != CONTEXT_EMBEDDING_DIMENSIONS:
            raise ValueError(
                "embedding dimensions 必须为 "
                f"{CONTEXT_EMBEDDING_DIMENSIONS}，实际为 {embedding.dimensions}"
            )
        if chunk_index < 0:
            raise ValueError("chunk_index 不能小于 0")
        now = indexed_at or utc_now()
        _require_timezone("indexed_at", now)
        values = {
            "id": item.id,
            "workspace_id": self.workspace_id,
            "content": item.content,
            "search_document": _build_search_document(item.content),
            "token_count": item.token_count,
            "source_kind": item.source.kind.value,
            "source_id": item.source.source_id,
            "source_locator": item.source.locator,
            "source_version": item.source.version or "",
            "chunk_index": chunk_index,
            "observed_at": item.source.observed_at,
            "priority": int(item.priority),
            "ttl_seconds": item.ttl_seconds,
            "embedding_provider": embedding.provider,
            "embedding_model": embedding.model,
            "embedding": list(embedding.values),
            "metadata_json": item.metadata,
            "indexed_at": now,
        }
        dialect_name = self._dialect_name()
        statement: Any
        if dialect_name == "postgresql":
            statement = postgresql_insert(context_chunks).values(**values)
        elif dialect_name == "sqlite":
            statement = sqlite_insert(context_chunks).values(**values)
        else:
            raise RuntimeError("Context Chunk 写入仅支持 PostgreSQL 和 SQLite 合同测试")
        update_values = {
            column.name: getattr(statement.excluded, column.name)
            for column in context_chunks.columns
            if column.name
            not in {
                "id",
                "workspace_id",
                "source_kind",
                "source_id",
                "source_version",
                "chunk_index",
            }
        }
        statement = statement.on_conflict_do_update(
            index_elements=[
                context_chunks.c.workspace_id,
                context_chunks.c.source_kind,
                context_chunks.c.source_id,
                context_chunks.c.source_version,
                context_chunks.c.chunk_index,
            ],
            set_=update_values,
        )
        self._set_tenant_context()
        self.session.execute(statement)
        self.session.commit()

    def hybrid_search(
        self,
        request: HybridSearchRequest,
        embedding: EmbeddingResult,
    ) -> list[RetrievedContext]:
        """执行 PostgreSQL 双路召回与 RRF 融合。"""

        if request.workspace_id != self.workspace_id:
            raise ValueError("检索请求与仓储工作空间不一致")
        if embedding.dimensions != CONTEXT_EMBEDDING_DIMENSIONS:
            raise ValueError(
                "embedding dimensions 必须为 "
                f"{CONTEXT_EMBEDDING_DIMENSIONS}，实际为 {embedding.dimensions}"
            )
        if self._dialect_name() != "postgresql":
            raise RuntimeError("混合排名必须在 PostgreSQL FTS + pgvector 上执行")
        self._set_tenant_context()
        rows = self.session.execute(
            HYBRID_SEARCH_SQL,
            {
                "workspace_id": self.workspace_id,
                "keyword_query": _build_search_document(request.query_text),
                "query_embedding": str(Vector(embedding.values)),
                "embedding_provider": embedding.provider,
                "embedding_model": embedding.model,
                "candidate_pool": request.candidate_pool,
                "rrf_k": request.rrf_k,
                "keyword_weight": request.keyword_weight,
                "semantic_weight": request.semantic_weight,
            },
        ).mappings()
        retrieved_at = request.observation_time()
        return [self._to_candidate(row, retrieved_at) for row in rows]

    def count(self) -> int:
        """返回当前工作空间的 Context Chunk 数量。"""

        self._set_tenant_context()
        rows = self.session.execute(
            select(context_chunks.c.id).where(context_chunks.c.workspace_id == self.workspace_id)
        )
        return len(rows.all())

    def _to_candidate(
        self,
        row: RowMapping,
        retrieved_at: datetime,
    ) -> RetrievedContext:
        """把数据库排名行还原为框架无关上下文候选。"""

        source_version = cast(str, row["source_version"])
        item = ContextItem(
            id=cast(str, row["id"]),
            workspace_id=cast(str, row["workspace_id"]),
            content=cast(str, row["content"]),
            token_count=cast(int, row["token_count"]),
            source=ContextSource(
                kind=ContextSourceKind(cast(str, row["source_kind"])),
                source_id=cast(str, row["source_id"]),
                locator=cast(str | None, row["source_locator"]),
                version=source_version or None,
                observed_at=cast(datetime, row["observed_at"]),
            ),
            priority=ContextPriority(cast(int, row["priority"])),
            ttl_seconds=cast(int | None, row["ttl_seconds"]),
            injection_reason=ContextInjectionReason.HYBRID_RETRIEVAL,
            retrieved_at=retrieved_at,
            metadata=cast(dict[str, Any], row["metadata_json"]),
        )
        return RetrievedContext(
            item=item,
            score=float(row["score"]),
            keyword_rank=_optional_int(row["keyword_rank"]),
            semantic_rank=_optional_int(row["semantic_rank"]),
        )

    def _set_tenant_context(self) -> None:
        """在 PostgreSQL 事务中设置 RLS 使用的工作空间上下文。"""

        if self._dialect_name() == "postgresql":
            self.session.execute(
                text("SELECT set_config('app.current_workspace_id', :workspace_id, true)"),
                {"workspace_id": self.workspace_id},
            )

    def _dialect_name(self) -> str:
        """返回当前 Session 绑定的数据库方言。"""

        if self.session.bind is None:
            raise RuntimeError("数据库会话尚未绑定 Engine")
        return str(self.session.bind.dialect.name)


def _build_search_document(value: str) -> str:
    """生成适合 PostgreSQL simple FTS 的中英文预分词文档。"""

    normalized = unicodedata.normalize("NFKC", value).lower()
    latin_tokens = re.findall(r"[a-z0-9_]+", normalized)
    cjk_characters = re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]", normalized)
    cjk_bigrams = [
        "".join(cjk_characters[index : index + 2]) for index in range(len(cjk_characters) - 1)
    ]
    tokens = [*latin_tokens, *cjk_characters, *cjk_bigrams]
    return " ".join(dict.fromkeys(tokens))


def _optional_int(value: object) -> int | None:
    """把 PostgreSQL 可空排名转换为 Python 整数。"""

    if value is None:
        return None
    if not isinstance(value, (int, float)):
        raise TypeError("PostgreSQL 排名必须是数值")
    return int(value)


def _require_timezone(name: str, value: datetime) -> None:
    """要求索引时间使用带时区 datetime。"""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须包含时区")
