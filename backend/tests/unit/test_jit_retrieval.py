"""JIT retrieval 应用协议测试。"""

from datetime import UTC, datetime

import pytest

from creatoros.application.context_retrieval import (
    ContextSelection,
    HybridSearchRequest,
    RetrievedContext,
)
from creatoros.application.jit_retrieval import (
    JITRetrievalRequest,
    JITRetrievalService,
)
from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPolicy,
    ContextPriority,
    ContextSource,
    ContextSourceKind,
)


class FixtureRetriever:
    """返回固定候选并记录 JIT 调用次数。"""

    def __init__(self, items: list[ContextItem]) -> None:
        """保存测试检索项。"""

        self.items = items
        self.calls = 0

    async def retrieve(
        self,
        request: HybridSearchRequest,
        policy: ContextPolicy,
    ) -> ContextSelection:
        """把预设项包装为检索选择。"""

        self.calls += 1
        candidates = tuple(
            RetrievedContext(
                item=item,
                score=0.02,
                semantic_rank=index,
            )
            for index, item in enumerate(self.items, start=1)
        )
        return ContextSelection(
            items=candidates,
            total_tokens=sum(item.token_count for item in self.items),
            omitted_candidates=0,
            embedding_provider="fixture",
            embedding_model="fixture-embedding-v1",
            embedding_dimensions=1536,
        )


def _item(
    item_id: str,
    kind: ContextSourceKind,
    *,
    workspace_id: str = "workspace-1",
    ttl_seconds: int = 300,
) -> ContextItem:
    """创建指定来源类别的现有或检索上下文。"""

    now = datetime(2026, 9, 3, 4, 0, tzinfo=UTC)
    return ContextItem(
        id=item_id,
        workspace_id=workspace_id,
        content=f"context {item_id}",
        token_count=100,
        source=ContextSource(
            kind=kind,
            source_id=f"source-{item_id}",
            observed_at=now,
        ),
        priority=ContextPriority.NORMAL,
        ttl_seconds=ttl_seconds,
        injection_reason=ContextInjectionReason.HYBRID_RETRIEVAL,
        retrieved_at=now,
    )


def _request(
    *,
    required: tuple[ContextSourceKind, ...],
    force: bool = False,
) -> JITRetrievalRequest:
    """创建固定时刻的上下文缺口请求。"""

    return JITRetrievalRequest(
        workspace_id="workspace-1",
        query_text="平台规则与证据",
        reason="生成前缺少可引用事实",
        required_source_kinds=required,
        force=force,
        retrieved_at=datetime(2026, 9, 3, 4, 1, tzinfo=UTC),
    )


@pytest.mark.asyncio
async def test_jit_reuses_valid_required_sources_without_retrieval() -> None:
    """现有上下文已满足来源缺口时不得重复检索。"""

    retriever = FixtureRetriever([])
    service = JITRetrievalService(retriever)
    existing = _item("evidence-1", ContextSourceKind.EVIDENCE)

    result = await service.retrieve_if_needed(
        _request(required=(ContextSourceKind.EVIDENCE,)),
        [existing],
        ContextPolicy(),
    )

    assert not result.triggered
    assert result.reused_item_ids == ("evidence-1",)
    assert result.selection is None
    assert retriever.calls == 0


@pytest.mark.asyncio
async def test_jit_retrieves_missing_source_and_marks_injection_reason() -> None:
    """缺少来源时必须触发检索并统一标记 JIT 注入原因。"""

    retrieved = _item("rule-1", ContextSourceKind.PLATFORM_RULE)
    retriever = FixtureRetriever([retrieved])
    service = JITRetrievalService(retriever)

    result = await service.retrieve_if_needed(
        _request(required=(ContextSourceKind.PLATFORM_RULE,)),
        [],
        ContextPolicy(),
    )

    assert result.triggered
    assert result.selection is not None
    assert result.selection.items[0].item.injection_reason is (ContextInjectionReason.JIT_RETRIEVAL)
    assert result.missing_source_kinds == ()
    assert retriever.calls == 1


@pytest.mark.asyncio
async def test_jit_reports_unresolved_source_gap() -> None:
    """检索后仍无所需来源时必须显式返回缺口。"""

    retriever = FixtureRetriever([_item("content-1", ContextSourceKind.CONTENT)])
    service = JITRetrievalService(retriever)

    result = await service.retrieve_if_needed(
        _request(required=(ContextSourceKind.EVIDENCE, ContextSourceKind.PLATFORM_RULE)),
        [],
        ContextPolicy(),
    )

    assert result.missing_source_kinds == (
        ContextSourceKind.EVIDENCE,
        ContextSourceKind.PLATFORM_RULE,
    )


@pytest.mark.asyncio
async def test_jit_force_refreshes_even_when_source_is_reusable() -> None:
    """显式强制刷新必须绕过复用短路但仍保留复用记录。"""

    retriever = FixtureRetriever([_item("evidence-2", ContextSourceKind.EVIDENCE)])
    service = JITRetrievalService(retriever)

    result = await service.retrieve_if_needed(
        _request(required=(ContextSourceKind.EVIDENCE,), force=True),
        [_item("evidence-1", ContextSourceKind.EVIDENCE)],
        ContextPolicy(),
    )

    assert result.triggered
    assert result.reused_item_ids == ("evidence-1",)
    assert retriever.calls == 1


@pytest.mark.asyncio
async def test_jit_rejects_cross_workspace_existing_context() -> None:
    """JIT 缺口判断不能读取其他工作空间的现有上下文。"""

    service = JITRetrievalService(FixtureRetriever([]))

    with pytest.raises(ValueError, match="其他工作空间"):
        await service.retrieve_if_needed(
            _request(required=(ContextSourceKind.EVIDENCE,)),
            [_item("foreign", ContextSourceKind.EVIDENCE, workspace_id="workspace-2")],
            ContextPolicy(),
        )
