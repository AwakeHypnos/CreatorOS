"""上下文领域契约测试。"""

from datetime import UTC, datetime, timedelta

import pytest

from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPolicy,
    ContextPriority,
    ContextSource,
    ContextSourceKind,
)


def _item(
    *,
    token_count: int = 120,
    priority: ContextPriority = ContextPriority.NORMAL,
    ttl_seconds: int | None = 300,
) -> ContextItem:
    """创建可覆盖 Token、优先级和 TTL 的测试上下文。"""

    observed_at = datetime(2026, 9, 2, 23, 0, tzinfo=UTC)
    return ContextItem(
        id="context-1",
        workspace_id="workspace-1",
        content="带来源的上下文事实",
        token_count=token_count,
        source=ContextSource(
            kind=ContextSourceKind.EVIDENCE,
            source_id="evidence-1",
            locator="creatoros://evidence/evidence-1",
            version="1",
            observed_at=observed_at,
        ),
        priority=priority,
        ttl_seconds=ttl_seconds,
        injection_reason=ContextInjectionReason.HYBRID_RETRIEVAL,
        retrieved_at=observed_at + timedelta(hours=1),
    )


def test_context_item_records_provenance_tokens_priority_ttl_and_reason() -> None:
    """ContextItem 必须完整保存用户要求的五类审计字段。"""

    item = _item()

    assert item.token_count == 120
    assert item.source.source_id == "evidence-1"
    assert item.source.observed_at.tzinfo is UTC
    assert item.priority is ContextPriority.NORMAL
    assert item.ttl_seconds == 300
    assert item.injection_reason is ContextInjectionReason.HYBRID_RETRIEVAL
    assert item.expires_at == item.retrieved_at + timedelta(seconds=300)
    assert not item.is_expired(item.retrieved_at + timedelta(seconds=299))
    assert item.is_expired(item.retrieved_at + timedelta(seconds=300))


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("token_count", 0),
        ("ttl_seconds", 0),
    ],
)
def test_context_item_rejects_invalid_token_and_ttl(
    field_name: str,
    value: int,
) -> None:
    """Token 计数和有限 TTL 必须使用正数。"""

    with pytest.raises(ValueError, match=field_name):
        _item(**{field_name: value})


def test_context_item_rejects_naive_source_and_retrieval_times() -> None:
    """来源观测和检索时间必须可比较且包含时区。"""

    with pytest.raises(ValueError, match="observed_at"):
        ContextSource(
            kind=ContextSourceKind.EVIDENCE,
            source_id="evidence-1",
            observed_at=datetime(2026, 9, 3),
        )
    item = _item()
    with pytest.raises(ValueError, match="at"):
        item.is_expired(datetime(2026, 9, 3))


def test_context_policy_filters_priority_size_and_expiration() -> None:
    """策略必须在选择前同时执行优先级、单项 Token 和 TTL 过滤。"""

    at = datetime(2026, 9, 3, 0, 4, tzinfo=UTC)
    policy = ContextPolicy(
        max_total_tokens=1_000,
        max_item_tokens=200,
        minimum_priority=ContextPriority.NORMAL,
    )

    assert policy.accepts(_item(), at=at)
    assert not policy.accepts(_item(priority=ContextPriority.LOW), at=at)
    assert not policy.accepts(_item(token_count=201), at=at)
    assert not policy.accepts(_item(ttl_seconds=60), at=at)
    assert ContextPolicy(
        max_total_tokens=1_000,
        max_item_tokens=200,
        allow_expired=True,
    ).accepts(_item(ttl_seconds=60), at=at)


def test_context_policy_exposes_compaction_threshold() -> None:
    """压缩触发阈值必须由明确 Token 比例决定。"""

    policy = ContextPolicy(
        max_total_tokens=1_000,
        max_item_tokens=500,
        compaction_trigger_ratio=0.8,
    )

    assert not policy.should_compact(799)
    assert policy.should_compact(800)
    with pytest.raises(ValueError, match="total_tokens"):
        policy.should_compact(-1)


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("max_total_tokens", 0),
        ("max_items", 0),
        ("max_item_tokens", 0),
        ("compaction_trigger_ratio", 0),
        ("compaction_trigger_ratio", 1.1),
    ],
)
def test_context_policy_rejects_invalid_limits(field_name: str, value: float) -> None:
    """上下文策略不能接受无效上限或压缩比例。"""

    with pytest.raises(ValueError, match=field_name):
        ContextPolicy(**{field_name: value})
