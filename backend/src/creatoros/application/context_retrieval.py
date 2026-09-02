"""上下文嵌入、混合检索和预算选择的应用边界。"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from creatoros.domain.context import ContextItem, ContextPolicy
from creatoros.domain.models import utc_now


@dataclass(frozen=True, slots=True)
class EmbeddingResult:
    """记录查询向量及生成它的模型版本。"""

    values: tuple[float, ...]
    provider: str
    model: str

    def __post_init__(self) -> None:
        """拒绝空向量、非有限数和不可追踪模型。"""

        if not self.values:
            raise ValueError("embedding values 不能为空")
        if not all(math.isfinite(value) for value in self.values):
            raise ValueError("embedding values 必须是有限数")
        if not self.provider.strip():
            raise ValueError("embedding provider 不能为空")
        if not self.model.strip():
            raise ValueError("embedding model 不能为空")

    @property
    def dimensions(self) -> int:
        """返回向量维度供仓储执行 Schema 一致性校验。"""

        return len(self.values)


class EmbeddingPort(Protocol):
    """隔离具体嵌入模型供应商。"""

    async def embed_query(self, text: str) -> EmbeddingResult:
        """为单个检索查询生成带版本的向量。"""

        ...


@dataclass(frozen=True, slots=True)
class HybridSearchRequest:
    """声明一次租户隔离的 PostgreSQL 混合检索参数。"""

    workspace_id: str
    query_text: str
    limit: int = 8
    candidate_pool: int = 40
    rrf_k: int = 60
    keyword_weight: float = 1.0
    semantic_weight: float = 1.0
    retrieved_at: datetime | None = None

    def __post_init__(self) -> None:
        """拒绝空查询、无效候选池和失真的融合参数。"""

        if not self.workspace_id.strip():
            raise ValueError("workspace_id 不能为空")
        if not self.query_text.strip():
            raise ValueError("query_text 不能为空")
        if self.limit <= 0:
            raise ValueError("limit 必须大于 0")
        if self.candidate_pool < self.limit:
            raise ValueError("candidate_pool 不能小于 limit")
        if self.rrf_k <= 0:
            raise ValueError("rrf_k 必须大于 0")
        if self.keyword_weight < 0 or self.semantic_weight < 0:
            raise ValueError("检索权重不能小于 0")
        if self.keyword_weight == 0 and self.semantic_weight == 0:
            raise ValueError("至少一个检索权重必须大于 0")
        if self.retrieved_at is not None:
            _require_timezone("retrieved_at", self.retrieved_at)

    def observation_time(self) -> datetime:
        """返回显式观测时间或当前 UTC 时间。"""

        return self.retrieved_at or utc_now()


@dataclass(frozen=True, slots=True)
class RetrievedContext:
    """保存混合检索候选及其两路排名和融合分数。"""

    item: ContextItem
    score: float
    keyword_rank: int | None = None
    semantic_rank: int | None = None

    def __post_init__(self) -> None:
        """要求候选至少被一路召回，并具有有限非负分数。"""

        if self.keyword_rank is None and self.semantic_rank is None:
            raise ValueError("候选必须至少包含一个召回排名")
        for name, value in (
            ("keyword_rank", self.keyword_rank),
            ("semantic_rank", self.semantic_rank),
        ):
            if value is not None and value <= 0:
                raise ValueError(f"{name} 必须大于 0")
        if not math.isfinite(self.score) or self.score < 0:
            raise ValueError("score 必须是有限非负数")


class ContextSearchPort(Protocol):
    """声明基础设施必须提供的混合召回能力。"""

    def hybrid_search(
        self,
        request: HybridSearchRequest,
        embedding: EmbeddingResult,
    ) -> Sequence[RetrievedContext]:
        """按融合分数降序返回租户内候选。"""

        ...


@dataclass(frozen=True, slots=True)
class ContextSelection:
    """描述经过 TTL、优先级和 Token 预算后的注入集合。"""

    items: tuple[RetrievedContext, ...]
    total_tokens: int
    omitted_candidates: int
    embedding_provider: str
    embedding_model: str
    embedding_dimensions: int


class ContextRetrievalService:
    """协调查询嵌入、混合召回和确定性上下文选择。"""

    def __init__(
        self,
        embedding_port: EmbeddingPort,
        search_port: ContextSearchPort,
    ) -> None:
        """注入模型和数据库端口，保持应用服务与实现解耦。"""

        self.embedding_port = embedding_port
        self.search_port = search_port

    async def retrieve(
        self,
        request: HybridSearchRequest,
        policy: ContextPolicy,
    ) -> ContextSelection:
        """在租户和预算边界内选择可注入的混合检索结果。"""

        embedding = await self.embedding_port.embed_query(request.query_text)
        candidates = self.search_port.hybrid_search(request, embedding)
        at = request.observation_time()
        selected: list[RetrievedContext] = []
        seen_ids: set[str] = set()
        total_tokens = 0
        for candidate in candidates:
            item = candidate.item
            if item.workspace_id != request.workspace_id:
                raise ValueError("混合检索返回了其他工作空间的上下文")
            if item.id in seen_ids:
                continue
            seen_ids.add(item.id)
            if not policy.accepts(item, at=at):
                continue
            if len(selected) >= min(request.limit, policy.max_items):
                break
            if total_tokens + item.token_count > policy.max_total_tokens:
                continue
            selected.append(candidate)
            total_tokens += item.token_count
        return ContextSelection(
            items=tuple(selected),
            total_tokens=total_tokens,
            omitted_candidates=max(0, len(candidates) - len(selected)),
            embedding_provider=embedding.provider,
            embedding_model=embedding.model,
            embedding_dimensions=embedding.dimensions,
        )


def _require_timezone(name: str, value: datetime) -> None:
    """要求检索观测时间包含时区。"""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须包含时区")
