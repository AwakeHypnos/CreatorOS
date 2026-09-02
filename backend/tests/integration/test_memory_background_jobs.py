"""策略记忆 Outbox Worker 与 Scheduler 集成测试。"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from creatoros.application.vertical_mvp_workflow import VerticalMVPAgentService
from creatoros.bootstrap import scheduler, worker
from creatoros.domain.memory import MemoryCandidate, StrategyMemoryStatus
from creatoros.domain.models import utc_now
from creatoros.infrastructure.agent_runtime_repository import SQLAlchemyAgentRuntimeStore
from creatoros.infrastructure.database import (
    OutboxEventModel,
    StrategyMemoryCandidateModel,
    StrategyMemoryModel,
)
from creatoros.infrastructure.llm import FixtureLLMAdapter
from creatoros.infrastructure.memory_lifecycle import SQLAlchemyMemoryLifecycleStore
from creatoros.infrastructure.repository import SQLAlchemyRepository


@pytest.mark.asyncio
async def test_completed_agent_queues_background_candidate_extraction(
    session_factory,
    monkeypatch,
) -> None:
    """Agent 成功后只登记 Outbox，Worker 才创建未确认候选。"""

    monkeypatch.setattr(worker, "SessionLocal", session_factory)
    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        repository.save_profile(
            {
                "goals": "验证后台策略候选",
                "skills": ["Python"],
                "resources": ["运行日志"],
                "audience": "工程师",
                "weekly_hours": 6,
            }
        )
        repository.add_evidence(
            {
                "title": "后台记忆提取",
                "content": "只有人工确认后才能成为长期策略记忆。",
                "source_type": "fixture",
                "source_id": "fixture://memory-worker",
                "observed_at": datetime.now(UTC),
                "confidence": "high",
            }
        )
        store = SQLAlchemyAgentRuntimeStore(session, "workspace-a")
        service = VerticalMVPAgentService(repository, FixtureLLMAdapter(), store)

        first = await service.run(idempotency_key="memory-worker")
        replay = await service.run(idempotency_key="memory-worker")

        assert first["run_id"] == replay["run_id"]
        assert (
            session.scalar(
                select(func.count())
                .select_from(OutboxEventModel)
                .where(OutboxEventModel.event_type == "memory.extract")
            )
            == 1
        )
        assert session.scalar(select(func.count()).select_from(StrategyMemoryCandidateModel)) == 0

    assert await worker.process_outbox_once() == 1
    assert await worker.process_outbox_once() == 0

    with session_factory() as session:
        candidate = session.scalar(select(StrategyMemoryCandidateModel))
        event = session.scalar(
            select(OutboxEventModel).where(OutboxEventModel.event_type == "memory.extract")
        )

        assert candidate is not None
        assert candidate.status == "proposed"
        assert candidate.source_run_id == first["run_id"]
        assert event is not None and event.processed_at is not None
        assert session.scalar(select(func.count()).select_from(StrategyMemoryModel)) == 0


def test_scheduler_expires_candidates_and_long_term_memories(
    session_factory,
    monkeypatch,
) -> None:
    """Scheduler 必须在独立进程边界执行候选和长期记忆 TTL。"""

    monkeypatch.setattr(scheduler, "SessionLocal", session_factory)
    now = utc_now()
    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        store = SQLAlchemyMemoryLifecycleStore(session, "workspace-a")
        candidate = MemoryCandidate(
            id="candidate-expired-job",
            workspace_id="workspace-a",
            content="过期候选",
            evidence_ids=("metric-1",),
            source_thread_id="thread-1",
            source_run_id="run-1",
            extraction_reason="测试 TTL",
            merge_key="ttl:test",
            proposed_at=now - timedelta(days=2),
            expires_at=now - timedelta(days=1),
        )
        store.save_candidate(candidate)
        memory = StrategyMemoryModel(
            id="memory-expired-job",
            workspace_id="workspace-a",
            content="过期长期记忆",
            evidence_ids=["metric-1"],
            source_candidate_ids=[candidate.id],
            merge_key="ttl:test",
            status=StrategyMemoryStatus.ACTIVE.value,
            confirmed_by="reviewer-a",
            confirmed_at=now - timedelta(days=30),
            version=1,
            expires_at=now - timedelta(days=1),
            confirmed=True,
            revoked=False,
            created_at=now - timedelta(days=30),
            updated_at=now - timedelta(days=30),
        )
        session.add(memory)
        session.commit()

    result = scheduler.process_memory_expiration_once()

    assert result.candidate_count == 1
    assert result.memory_count == 1
    with session_factory() as session:
        candidate_row = session.get(StrategyMemoryCandidateModel, candidate.id)
        memory_row = session.get(StrategyMemoryModel, memory.id)
        assert candidate_row is not None and candidate_row.status == "expired"
        assert memory_row is not None and memory_row.status == "expired"
