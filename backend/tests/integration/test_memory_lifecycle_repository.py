"""策略记忆后台生命周期 SQLAlchemy 适配器测试。"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from creatoros.domain.memory import (
    MemoryCandidate,
    MemoryCandidateStatus,
    MemoryMergePlan,
    StrategyMemoryStatus,
)
from creatoros.infrastructure.database import (
    StrategyMemoryCandidateModel,
    StrategyMemoryModel,
)
from creatoros.infrastructure.memory_lifecycle import SQLAlchemyMemoryLifecycleStore
from creatoros.infrastructure.repository import SQLAlchemyRepository

NOW = datetime(2026, 9, 3, 6, 0, tzinfo=UTC)


def _candidate(candidate_id: str, run_id: str) -> MemoryCandidate:
    """创建可持久化的未决候选。"""

    return MemoryCandidate(
        id=candidate_id,
        workspace_id="workspace-a",
        content="建议验证知识类内容的晚间发布窗口。",
        evidence_ids=(f"metric-{run_id}",),
        source_thread_id=f"thread-{run_id}",
        source_run_id=run_id,
        extraction_reason="复盘提出下一轮实验",
        merge_key="publishing-time:knowledge",
        proposed_at=NOW,
        expires_at=NOW + timedelta(days=14),
    )


def test_candidate_save_is_idempotent_and_tenant_bound(session_factory) -> None:
    """相同候选重放应复用，内容漂移或跨租户写入必须失败。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        store = SQLAlchemyMemoryLifecycleStore(session, "workspace-a")
        candidate = _candidate("candidate-1", "run-1")

        assert store.save_candidate(candidate) == candidate
        assert store.save_candidate(candidate) == candidate
        with pytest.raises(ValueError, match="内容发生漂移"):
            store.save_candidate(replace(candidate, content="漂移内容"))
        with pytest.raises(ValueError, match="工作空间不一致"):
            store.save_candidate(replace(candidate, workspace_id="workspace-b"))


def test_merge_is_atomic_and_resolves_every_source_candidate(session_factory) -> None:
    """合并事务必须同时保存新候选并解析全部来源候选。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        store = SQLAlchemyMemoryLifecycleStore(session, "workspace-a")
        first = store.save_candidate(_candidate("candidate-1", "run-1"))
        second = store.save_candidate(_candidate("candidate-2", "run-2"))
        plan = MemoryMergePlan(
            merge_key=first.merge_key,
            candidate_ids=(first.id, second.id),
            merged_content="两次复盘均建议验证知识类内容的晚间发布窗口。",
            evidence_ids=(*first.evidence_ids, *second.evidence_ids),
            rationale="同一策略维度需要合并",
        )
        merged = MemoryCandidate(
            id="candidate-merged",
            workspace_id="workspace-a",
            content=plan.merged_content,
            evidence_ids=plan.evidence_ids,
            source_thread_id="memory-merge",
            source_run_id="merge-run-1",
            extraction_reason=plan.rationale,
            merge_key=plan.merge_key,
            proposed_at=NOW + timedelta(hours=1),
            expires_at=NOW + timedelta(days=14),
        )

        result = store.apply_merge(
            plan,
            merged,
            resolved_at=NOW + timedelta(hours=1),
        )
        pending = store.list_pending_candidates("workspace-a")

        assert result == merged
        assert pending == (merged,)
        first_row = session.get(StrategyMemoryCandidateModel, first.id)
        second_row = session.get(StrategyMemoryCandidateModel, second.id)
        assert first_row is not None
        assert second_row is not None
        assert first_row.status == MemoryCandidateStatus.MERGED.value
        assert second_row.resolution_id == merged.id


def test_expiration_updates_candidates_and_active_memories_without_model_call(
    session_factory,
) -> None:
    """到期候选和长期记忆必须在同一确定性维护操作中失效。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        store = SQLAlchemyMemoryLifecycleStore(session, "workspace-a")
        candidate = replace(
            _candidate("candidate-expiring", "run-expiring"),
            proposed_at=NOW - timedelta(days=2),
            expires_at=NOW,
        )
        store.save_candidate(candidate)
        memory = StrategyMemoryModel(
            id="memory-expiring",
            workspace_id="workspace-a",
            content="临时发布窗口策略",
            evidence_ids=["metric-1"],
            source_candidate_ids=[candidate.id],
            merge_key=candidate.merge_key,
            status=StrategyMemoryStatus.ACTIVE.value,
            confirmed_by="reviewer-a",
            confirmed_at=NOW - timedelta(days=30),
            version=1,
            expires_at=NOW,
            confirmed=True,
            revoked=False,
            created_at=NOW - timedelta(days=30),
            updated_at=NOW - timedelta(days=30),
        )
        session.add(memory)
        session.commit()

        result = store.expire("workspace-a", at=NOW)

        assert result.candidate_count == 1
        assert result.memory_count == 1
        expired_candidate = store.list_pending_candidates("workspace-a")
        assert expired_candidate == ()
        assert memory.status == StrategyMemoryStatus.EXPIRED.value
