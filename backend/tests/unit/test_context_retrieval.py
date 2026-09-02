"""上下文混合检索应用边界测试。"""

from datetime import UTC, datetime

import pytest

from creatoros.application.context_retrieval import (
    ContextRetrievalService,
    EmbeddingResult,
    HybridSearchRequest,
    RetrievedContext,
)
from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPolicy,
    ContextPriority,
    ContextSource,
    ContextSourceKind,
)


class FixtureEmbeddingPort:
    """返回固定维度向量的测试嵌入端口。"""

    async def embed_query(self, text: str) -> EmbeddingResult:
        """为非空查询返回确定性向量。"""

        assert text.strip()
        return EmbeddingResult(
            values=(0.1, 0.2, 0.3),
            provider="fixture",
            model="fixture-embedding-v1",
        )


class FixtureSearchPort:
    """按预设顺序返回混合检索候选。"""

    def __init__(self, candidates: list[RetrievedContext]) -> None:
        """保存测试候选。"""

        self.candidates = candidates

    def hybrid_search(
        self,
        request: HybridSearchRequest,
        embedding: EmbeddingResult,
    ) -> list[RetrievedContext]:
        """校验查询向量后返回候选。"""

        assert embedding.dimensions == 3
        return self.candidates


def _candidate(
    item_id: str,
    *,
    workspace_id: str = "workspace-1",
    token_count: int = 100,
    priority: ContextPriority = ContextPriority.NORMAL,
    ttl_seconds: int | None = 300,
    score: float = 0.02,
) -> RetrievedContext:
    """创建带双路排名的确定性候选。"""

    now = datetime(2026, 9, 3, 1, 0, tzinfo=UTC)
    return RetrievedContext(
        item=ContextItem(
            id=item_id,
            workspace_id=workspace_id,
            content=f"context {item_id}",
            token_count=token_count,
            source=ContextSource(
                kind=ContextSourceKind.EVIDENCE,
                source_id=f"source-{item_id}",
                observed_at=now,
            ),
            priority=priority,
            ttl_seconds=ttl_seconds,
            injection_reason=ContextInjectionReason.HYBRID_RETRIEVAL,
            retrieved_at=now,
        ),
        score=score,
        keyword_rank=1,
        semantic_rank=2,
    )


@pytest.mark.asyncio
async def test_retrieval_selects_under_policy_and_token_budget() -> None:
    """服务必须过滤低优先级和过期项，并遵守总 Token 预算。"""

    candidates = [
        _candidate("accepted", token_count=120),
        _candidate("too-large", token_count=250),
        _candidate("low", priority=ContextPriority.LOW),
        _candidate("accepted-2", token_count=70),
    ]
    service = ContextRetrievalService(
        FixtureEmbeddingPort(),
        FixtureSearchPort(candidates),
    )
    request = HybridSearchRequest(
        workspace_id="workspace-1",
        query_text="Agent Runtime",
        retrieved_at=datetime(2026, 9, 3, 1, 1, tzinfo=UTC),
    )
    policy = ContextPolicy(
        max_total_tokens=200,
        max_item_tokens=200,
        minimum_priority=ContextPriority.NORMAL,
    )

    selection = await service.retrieve(request, policy)

    assert [candidate.item.id for candidate in selection.items] == [
        "accepted",
        "accepted-2",
    ]
    assert selection.total_tokens == 190
    assert selection.omitted_candidates == 2
    assert selection.embedding_model == "fixture-embedding-v1"
    assert selection.embedding_dimensions == 3


@pytest.mark.asyncio
async def test_retrieval_rejects_cross_workspace_candidate() -> None:
    """应用层必须再次拒绝基础设施返回的跨租户结果。"""

    service = ContextRetrievalService(
        FixtureEmbeddingPort(),
        FixtureSearchPort([_candidate("foreign", workspace_id="workspace-2")]),
    )
    request = HybridSearchRequest(
        workspace_id="workspace-1",
        query_text="tenant boundary",
        retrieved_at=datetime(2026, 9, 3, 1, 1, tzinfo=UTC),
    )

    with pytest.raises(ValueError, match="其他工作空间"):
        await service.retrieve(request, ContextPolicy())


def test_hybrid_request_rejects_invalid_fusion_parameters() -> None:
    """候选池和两路权重必须形成有效混合检索。"""

    with pytest.raises(ValueError, match="candidate_pool"):
        HybridSearchRequest(
            workspace_id="workspace-1",
            query_text="query",
            limit=10,
            candidate_pool=5,
        )
    with pytest.raises(ValueError, match="至少一个"):
        HybridSearchRequest(
            workspace_id="workspace-1",
            query_text="query",
            keyword_weight=0,
            semantic_weight=0,
        )


def test_retrieved_context_requires_rank_and_finite_score() -> None:
    """候选必须说明召回路径并拒绝非法融合分数。"""

    item = _candidate("valid").item
    with pytest.raises(ValueError, match="至少包含一个"):
        RetrievedContext(item=item, score=0.1)
    with pytest.raises(ValueError, match="score"):
        RetrievedContext(item=item, score=float("nan"), keyword_rank=1)
