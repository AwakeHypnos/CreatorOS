"""上下文压缩应用服务测试。"""

from datetime import UTC, datetime

import pytest

from creatoros.application.context_compaction import ContextCompactionService
from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPolicy,
    ContextPriority,
    ContextSource,
    ContextSourceKind,
)


class FixtureCompactionPort:
    """生成固定可审计摘要的测试压缩端口。"""

    def __init__(
        self,
        *,
        workspace_id: str = "workspace-1",
        token_count: int = 60,
        reason: ContextInjectionReason = ContextInjectionReason.COMPACTION_SUMMARY,
    ) -> None:
        """保存摘要边界并记录调用次数。"""

        self.workspace_id = workspace_id
        self.token_count = token_count
        self.reason = reason
        self.calls = 0

    async def compact(
        self,
        *,
        workspace_id: str,
        items: tuple[ContextItem, ...],
        max_tokens: int,
        at: datetime,
    ) -> ContextItem:
        """返回包含被压缩来源 ID 的摘要。"""

        self.calls += 1
        assert workspace_id == "workspace-1"
        return ContextItem(
            id="summary-1",
            workspace_id=self.workspace_id,
            content="压缩后的线程上下文",
            token_count=self.token_count,
            source=ContextSource(
                kind=ContextSourceKind.THREAD,
                source_id="thread-1:compaction-1",
                observed_at=at,
            ),
            priority=ContextPriority.HIGH,
            ttl_seconds=300,
            injection_reason=self.reason,
            retrieved_at=at,
            metadata={"source_item_ids": [item.id for item in items]},
        )


def _item(
    item_id: str,
    *,
    token_count: int,
    priority: ContextPriority = ContextPriority.NORMAL,
    workspace_id: str = "workspace-1",
) -> ContextItem:
    """创建指定 Token 和优先级的测试上下文。"""

    now = datetime(2026, 9, 3, 3, 0, tzinfo=UTC)
    return ContextItem(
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
        ttl_seconds=300,
        injection_reason=ContextInjectionReason.HYBRID_RETRIEVAL,
        retrieved_at=now,
    )


@pytest.mark.asyncio
async def test_compaction_preserves_required_and_replaces_other_items() -> None:
    """达到阈值后必须保留 REQUIRED 项并用单一摘要替换其他项。"""

    port = FixtureCompactionPort(token_count=50)
    service = ContextCompactionService(port)
    policy = ContextPolicy(
        max_total_tokens=300,
        max_item_tokens=200,
        compaction_trigger_ratio=0.8,
    )
    at = datetime(2026, 9, 3, 3, 1, tzinfo=UTC)

    result = await service.compact(
        [
            _item("required", token_count=100, priority=ContextPriority.REQUIRED),
            _item("history-1", token_count=90),
            _item("history-2", token_count=80),
        ],
        policy,
        at=at,
    )

    assert [item.id for item in result.items] == ["required", "summary-1"]
    assert result.original_tokens == 270
    assert result.compacted_tokens == 150
    assert result.removed_item_ids == ("history-1", "history-2")
    assert result.compacted
    assert port.calls == 1


@pytest.mark.asyncio
async def test_compaction_skips_below_threshold() -> None:
    """未达到阈值时不得调用压缩模型。"""

    port = FixtureCompactionPort()
    service = ContextCompactionService(port)
    policy = ContextPolicy(
        max_total_tokens=500,
        max_item_tokens=200,
        compaction_trigger_ratio=0.8,
    )
    item = _item("short", token_count=100)

    result = await service.compact(
        [item],
        policy,
        at=datetime(2026, 9, 3, 3, 1, tzinfo=UTC),
    )

    assert result.items == (item,)
    assert not result.compacted
    assert port.calls == 0


@pytest.mark.asyncio
async def test_compaction_refuses_required_context_over_budget() -> None:
    """REQUIRED 上下文超预算时必须显式失败而不是静默裁剪。"""

    port = FixtureCompactionPort()
    service = ContextCompactionService(port)
    policy = ContextPolicy(max_total_tokens=200, max_item_tokens=200)

    with pytest.raises(ValueError, match="REQUIRED"):
        await service.compact(
            [
                _item(
                    "required-1",
                    token_count=150,
                    priority=ContextPriority.REQUIRED,
                ),
                _item(
                    "required-2",
                    token_count=100,
                    priority=ContextPriority.REQUIRED,
                ),
            ],
            policy,
            at=datetime(2026, 9, 3, 3, 1, tzinfo=UTC),
        )
    assert port.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("port", "error"),
    [
        (FixtureCompactionPort(workspace_id="workspace-2"), "其他工作空间"),
        (
            FixtureCompactionPort(reason=ContextInjectionReason.HYBRID_RETRIEVAL),
            "COMPACTION_SUMMARY",
        ),
        (FixtureCompactionPort(token_count=201), "Token 预算"),
    ],
)
async def test_compaction_revalidates_summary(
    port: FixtureCompactionPort,
    error: str,
) -> None:
    """压缩端口返回的摘要不能绕过租户、原因和 Token 校验。"""

    service = ContextCompactionService(port)
    policy = ContextPolicy(
        max_total_tokens=300,
        max_item_tokens=200,
        compaction_trigger_ratio=0.5,
    )

    with pytest.raises(ValueError, match=error):
        await service.compact(
            [
                _item("history-1", token_count=100),
                _item("history-2", token_count=100),
            ],
            policy,
            at=datetime(2026, 9, 3, 3, 1, tzinfo=UTC),
        )
