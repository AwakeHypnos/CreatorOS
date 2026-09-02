"""线程外长期策略记忆领域契约测试。"""

from datetime import UTC, datetime, timedelta

import pytest

from creatoros.domain.memory import (
    MemoryCandidate,
    MemoryCandidateStatus,
    MemoryMergePlan,
    StrategyMemory,
    StrategyMemoryStatus,
)

NOW = datetime(2026, 9, 3, 4, 0, tzinfo=UTC)


def _candidate(**overrides) -> MemoryCandidate:
    """创建待人工确认的线程提取候选。"""

    values = {
        "id": "candidate-1",
        "workspace_id": "workspace-a",
        "content": "知识类内容在晚间发布可能更适合当前账号。",
        "evidence_ids": ("metric-1", "content-1"),
        "source_thread_id": "thread-1",
        "source_run_id": "run-1",
        "extraction_reason": "用户完成复盘并形成下一轮实验",
        "merge_key": "publishing-time:knowledge",
        "proposed_at": NOW,
        "expires_at": NOW + timedelta(days=14),
    }
    values.update(overrides)
    return MemoryCandidate(**values)


def _memory(**overrides) -> StrategyMemory:
    """创建已经人工确认的长期策略记忆。"""

    values = {
        "id": "memory-1",
        "workspace_id": "workspace-a",
        "content": "知识类内容优先在晚间做两周对照实验。",
        "evidence_ids": ("metric-1", "content-1"),
        "source_candidate_ids": ("candidate-1",),
        "merge_key": "publishing-time:knowledge",
        "confirmed_by": "reviewer-a",
        "confirmed_at": NOW,
        "created_at": NOW,
        "updated_at": NOW,
        "expires_at": NOW + timedelta(days=30),
    }
    values.update(overrides)
    return StrategyMemory(**values)


def test_candidate_is_not_active_memory_and_expires_before_confirmation() -> None:
    """线程提取候选只有未决且未过期时才能进入人工确认。"""

    candidate = _candidate()

    assert candidate.status is MemoryCandidateStatus.PROPOSED
    assert candidate.can_confirm(NOW + timedelta(days=1))
    assert not candidate.can_confirm(NOW + timedelta(days=14))


def test_resolved_candidate_requires_resolution_time_and_identifier() -> None:
    """已合并、确认、拒绝或过期候选必须留下解析事实。"""

    with pytest.raises(ValueError, match="resolved_at"):
        _candidate(status=MemoryCandidateStatus.REJECTED)

    rejected = _candidate(
        status=MemoryCandidateStatus.REJECTED,
        resolved_at=NOW + timedelta(hours=1),
        resolution_id="decision-1",
    )

    assert not rejected.can_confirm(NOW + timedelta(hours=2))


def test_only_active_unexpired_strategy_memory_can_be_injected() -> None:
    """长期策略记忆在撤销或到期后不得跨线程注入。"""

    memory = _memory()
    revoked = _memory(status=StrategyMemoryStatus.REVOKED)

    assert memory.is_active(NOW + timedelta(days=1))
    assert not memory.is_active(NOW + timedelta(days=30))
    assert not revoked.is_active(NOW + timedelta(days=1))


def test_strategy_memory_requires_human_confirmation_identity() -> None:
    """没有确认人或候选来源的模型结论不能成为长期记忆。"""

    with pytest.raises(ValueError, match="confirmed_by"):
        _memory(confirmed_by=" ")
    with pytest.raises(ValueError, match="source_candidate_ids"):
        _memory(source_candidate_ids=())


def test_merge_plan_requires_multiple_candidates_and_unique_evidence() -> None:
    """后台合并计划必须保留全部候选和去重后的证据来源。"""

    plan = MemoryMergePlan(
        merge_key="publishing-time:knowledge",
        candidate_ids=("candidate-1", "candidate-2"),
        merged_content="两次复盘都建议验证知识类内容的晚间发布窗口。",
        evidence_ids=("metric-1", "metric-2"),
        rationale="两个候选属于同一账号策略维度",
    )

    assert len(plan.candidate_ids) == 2
    with pytest.raises(ValueError, match="candidate_ids 不能重复"):
        MemoryMergePlan(
            merge_key=plan.merge_key,
            candidate_ids=("candidate-1", "candidate-1"),
            merged_content=plan.merged_content,
            evidence_ids=plan.evidence_ids,
            rationale=plan.rationale,
        )
