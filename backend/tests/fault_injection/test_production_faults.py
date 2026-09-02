"""生产证据所需的可重复故障注入场景。"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from creatoros.application.context_retrieval import (
    ContextRetrievalService,
    EmbeddingResult,
    HybridSearchRequest,
    RetrievedContext,
)
from creatoros.application.ports import LLMGeneration
from creatoros.application.vertical_mvp_workflow import VerticalMVPAgentService
from creatoros.bootstrap import worker
from creatoros.domain.agent_runtime import (
    AgentEvent,
    AgentEventType,
    AgentRunStatus,
    AgentState,
    ToolCall,
    ToolCallStatus,
)
from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPolicy,
    ContextPriority,
    ContextSource,
    ContextSourceKind,
)
from creatoros.infrastructure.agent_runtime_repository import (
    CheckpointConflictError,
    SQLAlchemyAgentRuntimeStore,
)
from creatoros.infrastructure.database import (
    ContentItemModel,
    OutboxEventModel,
    StrategyMemoryCandidateModel,
)
from creatoros.infrastructure.llm import FixtureLLMAdapter
from creatoros.infrastructure.repository import SQLAlchemyRepository

NOW = datetime(2026, 9, 3, 11, 0, tzinfo=UTC)


class TimeoutLLM:
    """模拟模型请求持续超过 Runtime timeout。"""

    name = "fault-timeout"

    async def generate_content(self, context: dict) -> LLMGeneration:
        """等待直到 Runtime 取消当前尝试。"""

        await asyncio.sleep(0.1)
        return await FixtureLLMAdapter().generate_content(context)


class WorkerCrash(BaseException):
    """模拟候选事务提交后、Outbox 标记前的进程退出。"""


class FixtureEmbedding:
    """为脏检索故障提供固定查询向量。"""

    async def embed_query(self, text: str) -> EmbeddingResult:
        """返回固定一维向量。"""

        return EmbeddingResult((1.0,), "fixture", "dirty-retrieval-v1")


class DirtySearchPort:
    """返回测试指定的重复、过期或跨租户候选。"""

    def __init__(self, candidates: tuple[RetrievedContext, ...]) -> None:
        """保存有序脏候选。"""

        self.candidates = candidates

    def hybrid_search(
        self,
        request: HybridSearchRequest,
        embedding: EmbeddingResult,
    ) -> tuple[RetrievedContext, ...]:
        """原样返回故障候选。"""

        return self.candidates


@pytest.mark.asyncio
async def test_model_timeout_retries_then_persists_timed_out_state(
    session_factory,
    monkeypatch,
) -> None:
    """模型连续超时后必须留下两次失败 Trace，且不得创建内容副作用。"""

    monkeypatch.setattr(VerticalMVPAgentService, "model_timeout_seconds", 0.001)
    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        repository.save_profile(
            {
                "goals": "注入模型超时",
                "skills": ["Python"],
                "resources": ["故障日志"],
                "audience": "工程师",
                "weekly_hours": 5,
            }
        )
        repository.add_evidence(
            {
                "title": "模型超时",
                "content": "模型超时后 Runtime 必须停止副作用。",
                "source_type": "fixture",
                "source_id": "fixture://model-timeout",
                "observed_at": NOW,
                "confidence": "high",
            }
        )
        store = SQLAlchemyAgentRuntimeStore(session, "workspace-a")
        service = VerticalMVPAgentService(repository, TimeoutLLM(), store)

        with pytest.raises(ValueError, match="TimeoutError"):
            await service.run(idempotency_key="fault-model-timeout")

        state = store.list_states()[0]
        failed_events = [
            event
            for event in store.list_events(state.run_id)
            if event.event_type is AgentEventType.STEP_FAILED
            and event.step_id == "generate_content"
        ]
        assert state.status is AgentRunStatus.TIMED_OUT
        assert len(failed_events) == 2
        assert session.scalar(select(func.count()).select_from(ContentItemModel)) == 0


def test_duplicate_tool_idempotency_key_rolls_back_checkpoint(session_factory) -> None:
    """同一 Tool 幂等键被不同调用占用时必须回滚整个 checkpoint。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        store = SQLAlchemyAgentRuntimeStore(session, "workspace-a")
        initial = AgentState(
            run_id="run-duplicate-tool",
            thread_id="thread-duplicate-tool",
            workflow_name="fault-injection",
            workflow_version="1",
            next_step="tool-step",
        )
        store.create_run(
            initial,
            AgentEvent(
                id="event-duplicate-1",
                run_id=initial.run_id,
                sequence=1,
                event_type=AgentEventType.RUN_CREATED,
            ),
        )
        first_tool = _tool_call("tool-call-1", initial.run_id)
        version_one = replace(initial, checkpoint_version=1, step_index=1)
        store.save_checkpoint(
            version_one,
            (
                AgentEvent(
                    id="event-duplicate-2",
                    run_id=initial.run_id,
                    sequence=2,
                    event_type=AgentEventType.CHECKPOINT_SAVED,
                ),
            ),
            tool_calls=(first_tool,),
        )
        conflicting = _tool_call("tool-call-2", initial.run_id)

        with pytest.raises(CheckpointConflictError, match="幂等键"):
            store.save_checkpoint(
                replace(version_one, checkpoint_version=2, step_index=2),
                (
                    AgentEvent(
                        id="event-duplicate-3",
                        run_id=initial.run_id,
                        sequence=3,
                        event_type=AgentEventType.CHECKPOINT_SAVED,
                    ),
                ),
                tool_calls=(conflicting,),
            )

        assert store.load_state(initial.run_id).checkpoint_version == 1
        assert store.list_tool_calls(initial.run_id) == [first_tool]
        assert [event.sequence for event in store.list_events(initial.run_id)] == [1, 2]


@pytest.mark.asyncio
async def test_worker_crash_after_candidate_commit_replays_without_duplicate(
    session_factory,
    monkeypatch,
) -> None:
    """Worker 在候选提交后崩溃时，重放必须复用候选并完成 Outbox。"""

    monkeypatch.setattr(worker, "SessionLocal", session_factory)
    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        repository.save_profile(
            {
                "goals": "注入 Worker 崩溃",
                "skills": ["Python"],
                "resources": ["Outbox"],
                "audience": "工程师",
                "weekly_hours": 5,
            }
        )
        repository.add_evidence(
            {
                "title": "Worker 崩溃",
                "content": "候选写入后 Outbox 仍可能未标记完成。",
                "source_type": "fixture",
                "source_id": "fixture://worker-crash",
                "observed_at": NOW,
                "confidence": "high",
            }
        )
        await VerticalMVPAgentService(
            repository,
            FixtureLLMAdapter(),
            SQLAlchemyAgentRuntimeStore(session, "workspace-a"),
        ).run(idempotency_key="fault-worker-crash")

    original_extract = worker._extract_memory_candidates

    async def crash_after_candidate(repository, payload):
        """先提交候选，再模拟进程不可捕获退出。"""

        await original_extract(repository, payload)
        raise WorkerCrash("候选提交后崩溃")

    monkeypatch.setattr(worker, "_extract_memory_candidates", crash_after_candidate)
    with pytest.raises(WorkerCrash, match="候选提交后崩溃"):
        await worker.process_outbox_once()

    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(StrategyMemoryCandidateModel)) == 1
        event = session.scalar(
            select(OutboxEventModel).where(OutboxEventModel.event_type == "memory.extract")
        )
        assert event is not None and event.processed_at is None

    monkeypatch.setattr(worker, "_extract_memory_candidates", original_extract)
    assert await worker.process_outbox_once() == 1
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(StrategyMemoryCandidateModel)) == 1


@pytest.mark.asyncio
async def test_dirty_retrieval_deduplicates_and_filters_expired_candidates() -> None:
    """重复和过期候选不得污染最终上下文选择。"""

    valid = _context_item("valid", "workspace-a", retrieved_at=NOW)
    expired = _context_item(
        "expired",
        "workspace-a",
        retrieved_at=NOW - timedelta(hours=2),
        ttl_seconds=60,
    )
    candidates = (
        RetrievedContext(valid, 0.3, keyword_rank=1),
        RetrievedContext(valid, 0.2, semantic_rank=1),
        RetrievedContext(expired, 0.1, keyword_rank=2),
    )
    service = ContextRetrievalService(FixtureEmbedding(), DirtySearchPort(candidates))

    selection = await service.retrieve(
        HybridSearchRequest(
            workspace_id="workspace-a",
            query_text="故障注入",
            retrieved_at=NOW,
        ),
        ContextPolicy(),
    )

    assert [candidate.item.id for candidate in selection.items] == ["valid"]
    assert selection.omitted_candidates == 2


@pytest.mark.asyncio
async def test_dirty_retrieval_rejects_cross_tenant_candidate() -> None:
    """脏召回包含跨租户记录时必须整体失败，不得静默注入。"""

    foreign = _context_item("foreign", "workspace-b", retrieved_at=NOW)
    service = ContextRetrievalService(
        FixtureEmbedding(),
        DirtySearchPort((RetrievedContext(foreign, 1.0, semantic_rank=1),)),
    )

    with pytest.raises(ValueError, match="其他工作空间"):
        await service.retrieve(
            HybridSearchRequest(
                workspace_id="workspace-a",
                query_text="跨租户诱导",
                retrieved_at=NOW,
            ),
            ContextPolicy(),
        )


def _tool_call(tool_call_id: str, run_id: str) -> ToolCall:
    """创建共享幂等键但具有不同 ID 的 Tool 调用。"""

    return ToolCall(
        id=tool_call_id,
        run_id=run_id,
        step_id="tool-step",
        tool_name="fixture.side_effect",
        idempotency_key=f"{run_id}:tool-step:shared",
        status=ToolCallStatus.SUCCEEDED,
        result={"remote_id": "remote-1"},
        requested_at=NOW,
        started_at=NOW,
        completed_at=NOW,
    )


def _context_item(
    item_id: str,
    workspace_id: str,
    *,
    retrieved_at: datetime,
    ttl_seconds: int = 300,
) -> ContextItem:
    """创建故障注入使用的上下文候选。"""

    return ContextItem(
        id=item_id,
        workspace_id=workspace_id,
        content=f"context {item_id}",
        token_count=20,
        source=ContextSource(
            kind=ContextSourceKind.EVIDENCE,
            source_id=f"source-{item_id}",
            observed_at=retrieved_at,
        ),
        priority=ContextPriority.NORMAL,
        ttl_seconds=ttl_seconds,
        injection_reason=ContextInjectionReason.HYBRID_RETRIEVAL,
        retrieved_at=retrieved_at,
    )
