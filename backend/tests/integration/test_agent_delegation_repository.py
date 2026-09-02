"""子 Agent 委托存储与引用解析器集成测试。"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, inspect, select

from creatoros.domain.agent_delegation import (
    DelegatedAgentRole,
    DelegationContextRef,
    DelegationInputKind,
    DelegationResult,
    DelegationStatus,
    DelegationTask,
)
from creatoros.domain.agent_runtime import AgentBudget, AgentUsage
from creatoros.infrastructure.agent_delegation import (
    SQLAlchemyDelegationContextResolver,
    SQLAlchemyDelegationStore,
)
from creatoros.infrastructure.database import (
    AgentDelegationResultModel,
    AgentDelegationTaskModel,
)
from creatoros.infrastructure.repository import SQLAlchemyRepository

NOW = datetime(2026, 9, 3, 10, 0, tzinfo=UTC)


def _task() -> DelegationTask:
    """创建可持久化研究委托。"""

    return DelegationTask(
        id="delegation-task-1",
        workspace_id="workspace-a",
        parent_run_id="parent-run-1",
        parent_step_id="delegate_research",
        role=DelegatedAgentRole.RESEARCHER,
        objective="核验输入证据",
        input_refs=(
            DelegationContextRef(
                id="ref-evidence-1",
                kind=DelegationInputKind.EVIDENCE,
                source_id="evidence-1",
                token_count=40,
                injection_reason="研究任务需要事实",
            ),
        ),
        output_schema="creatoros.research-brief.v1",
        allowed_tools=("evidence.read",),
        budget=AgentBudget(
            max_steps=3,
            max_tool_calls=3,
            max_input_tokens=1_000,
            max_output_tokens=500,
            max_elapsed_seconds=30,
            max_cost_usd=1,
        ),
        created_at=NOW,
        updated_at=NOW,
        deadline_at=NOW + timedelta(minutes=1),
    )


def test_delegation_store_persists_state_and_result_atomically(session_factory) -> None:
    """委托任务必须独立保存状态，并与成功结果在同一事务完成。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        store = SQLAlchemyDelegationStore(session, "workspace-a")
        task = _task()

        created = store.create(task)
        running = created.transition(
            DelegationStatus.RUNNING,
            at=NOW + timedelta(seconds=1),
        )
        store.save_task(running)
        result = DelegationResult(
            task_id=task.id,
            output_schema=task.output_schema,
            artifact_ids=("artifact-research",),
            evidence_ids=("evidence-1",),
            summary="证据已核验",
            usage=AgentUsage(steps=1, tool_calls=1, input_tokens=40, output_tokens=20),
            completed_at=NOW + timedelta(seconds=2),
            output_data={
                "findings": ["证据支持显式引用边界"],
                "evidence_ids": ["evidence-1"],
            },
        )
        succeeded = running.transition(
            DelegationStatus.SUCCEEDED,
            at=result.completed_at,
        )

        store.complete(succeeded, result)

        assert store.create(task).status is DelegationStatus.SUCCEEDED
        assert store.load_result(task.id) == result
        assert session.scalar(select(func.count()).select_from(AgentDelegationTaskModel)) == 1
        assert session.scalar(select(func.count()).select_from(AgentDelegationResultModel)) == 1
        resolved = SQLAlchemyDelegationContextResolver(session, "workspace-a").resolve(
            "workspace-a",
            DelegationContextRef(
                id="ref-research-result",
                kind=DelegationInputKind.DELEGATION_RESULT,
                source_id=task.id,
                token_count=30,
                injection_reason="创作任务消费研究结果",
            ),
        )
        assert resolved.payload["output_data"] == result.output_data


def test_delegation_store_rejects_envelope_drift_and_cross_tenant(session_factory) -> None:
    """相同任务 ID 不得更换目标，其他工作空间也不得读取结果。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        store = SQLAlchemyDelegationStore(session, "workspace-a")
        task = _task()
        store.create(task)

        with pytest.raises(ValueError, match="信封发生漂移"):
            store.create(replace(task, objective="替换后的目标"))
        assert SQLAlchemyDelegationStore(session, "workspace-b").load_result(task.id) is None


def test_resolver_reads_only_owned_evidence_and_active_memory(session_factory) -> None:
    """解析器必须执行租户过滤，并拒绝已撤销长期记忆。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        evidence = repository.add_evidence(
            {
                "title": "委托证据",
                "content": "子 Agent 只读取显式引用。",
                "source_type": "fixture",
                "source_id": "fixture://delegation",
                "observed_at": NOW,
                "confidence": "high",
            }
        )
        candidate = repository.create_strategy_memory("保持证据优先", [evidence.id])
        memory = repository.set_strategy_memory(candidate.id, True)
        resolver = SQLAlchemyDelegationContextResolver(session, "workspace-a")

        evidence_input = resolver.resolve(
            "workspace-a",
            replace(_task().input_refs[0], source_id=evidence.id),
        )
        memory_ref = DelegationContextRef(
            id="ref-memory-1",
            kind=DelegationInputKind.STRATEGY_MEMORY,
            source_id=memory.id,
            token_count=20,
            injection_reason="创作任务使用已确认策略",
        )
        memory_input = resolver.resolve("workspace-a", memory_ref)

        assert evidence_input.payload["content"] == evidence.content
        assert memory_input.payload["content"] == memory.content
        repository.set_strategy_memory(memory.id, False)
        with pytest.raises(ValueError, match="不是 active"):
            resolver.resolve("workspace-a", memory_ref)
        with pytest.raises(ValueError, match="工作空间不一致"):
            resolver.resolve("workspace-b", _task().input_refs[0])


def test_delegation_tables_are_separate_from_parent_checkpoints(session_factory) -> None:
    """委托任务和结果必须使用独立表，而非写入父 Agent checkpoint JSON。"""

    with session_factory() as session:
        table_names = set(inspect(session.bind).get_table_names())

        assert "agent_delegation_tasks" in table_names
        assert "agent_delegation_results" in table_names
