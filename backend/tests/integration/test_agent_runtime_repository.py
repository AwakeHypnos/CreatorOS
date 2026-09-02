"""Agent Runtime SQLAlchemy 存储集成测试。"""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from creatoros.application.agent_runtime_ports import CheckpointConflictError
from creatoros.domain.agent_runtime import (
    AgentEvent,
    AgentEventType,
    AgentRunStatus,
    AgentState,
    AgentUsage,
    Artifact,
    ArtifactKind,
    ToolCall,
    ToolCallStatus,
)
from creatoros.infrastructure.agent_runtime_repository import SQLAlchemyAgentRuntimeStore
from creatoros.infrastructure.database import WorkspaceModel


def _create_store(session_factory, workspace_id: str = "workspace-1"):
    """创建带工作空间的 Runtime 测试存储。"""

    session = session_factory()
    session.add(WorkspaceModel(id=workspace_id, name=workspace_id))
    session.commit()
    return session, SQLAlchemyAgentRuntimeStore(session, workspace_id)


def _initial_state(run_id: str = "run-1") -> AgentState:
    """生成版本 0 的确定性测试状态。"""

    now = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)
    return AgentState(
        run_id=run_id,
        thread_id="thread-1",
        workflow_name="test-workflow",
        workflow_version="1",
        next_step="load_context",
        input_data={"topic": "Agent Runtime"},
        created_at=now,
        updated_at=now,
    )


def _created_event(run_id: str = "run-1") -> AgentEvent:
    """生成 Run 的首个 Trace 事件。"""

    return AgentEvent(
        id=f"{run_id}-event-1",
        run_id=run_id,
        sequence=1,
        event_type=AgentEventType.RUN_CREATED,
        occurred_at=datetime(2026, 9, 2, 12, 0, tzinfo=UTC),
    )


def test_create_and_load_initial_checkpoint(session_factory) -> None:
    """创建 Run 时必须原子保存版本 0 checkpoint 和首个事件。"""

    session, store = _create_store(session_factory)
    state = _initial_state()

    store.create_run(state, _created_event())

    assert store.load_state("run-1") == state
    assert [event.sequence for event in store.list_events("run-1")] == [1]
    session.close()


def test_checkpoint_atomically_saves_trace_tool_and_artifact(session_factory) -> None:
    """推进 checkpoint 时必须同时保存事件、Tool 和 Artifact。"""

    session, store = _create_store(session_factory)
    initial = _initial_state()
    store.create_run(initial, _created_event())
    now = datetime(2026, 9, 2, 12, 1, tzinfo=UTC)
    state = replace(
        initial,
        status=AgentRunStatus.RUNNING,
        next_step="generate",
        step_index=1,
        checkpoint_version=1,
        state_data={"profile_loaded": True},
        usage=AgentUsage(steps=1, elapsed_ms=25),
        updated_at=now,
    )
    tool_call = ToolCall(
        id="tool-1",
        run_id=state.run_id,
        step_id="load_context",
        tool_name="get_workspace_profile",
        idempotency_key="run-1:load_context:1",
        status=ToolCallStatus.SUCCEEDED,
        result={"profile_id": "profile-1"},
        requested_at=now,
        started_at=now,
        completed_at=now,
    )
    artifact = Artifact(
        id="artifact-1",
        run_id=state.run_id,
        step_id="load_context",
        kind=ArtifactKind.JSON,
        name="context",
        locator="artifact://run-1/context",
        media_type="application/json",
        size_bytes=20,
        sha256="a" * 64,
        created_at=now,
    )
    events = [
        AgentEvent(
            id="event-2",
            run_id=state.run_id,
            sequence=2,
            event_type=AgentEventType.TOOL_CALL_COMPLETED,
            step_id="load_context",
            tool_call_id=tool_call.id,
            occurred_at=now,
        ),
        AgentEvent(
            id="event-3",
            run_id=state.run_id,
            sequence=3,
            event_type=AgentEventType.ARTIFACT_CREATED,
            step_id="load_context",
            artifact_id=artifact.id,
            occurred_at=now,
        ),
        AgentEvent(
            id="event-4",
            run_id=state.run_id,
            sequence=4,
            event_type=AgentEventType.CHECKPOINT_SAVED,
            step_id="load_context",
            payload={"checkpoint_version": 1},
            occurred_at=now,
        ),
    ]

    store.save_checkpoint(state, events, tool_calls=[tool_call], artifacts=[artifact])

    assert store.load_state("run-1") == state
    assert [item.sequence for item in store.list_events("run-1")] == [1, 2, 3, 4]
    assert store.list_tool_calls("run-1") == [tool_call]
    assert store.list_artifacts("run-1") == [artifact]
    session.close()


def test_checkpoint_retry_is_idempotent(session_factory) -> None:
    """提交结果不确定后的相同 checkpoint 重试不得重复写入事件。"""

    session, store = _create_store(session_factory)
    initial = _initial_state()
    store.create_run(initial, _created_event())
    state = replace(initial, checkpoint_version=1, step_index=1)
    event = AgentEvent(
        id="event-2",
        run_id="run-1",
        sequence=2,
        event_type=AgentEventType.CHECKPOINT_SAVED,
    )

    store.save_checkpoint(state, [event])
    store.save_checkpoint(state, [event])

    assert [item.sequence for item in store.list_events("run-1")] == [1, 2]
    session.close()


def test_stale_checkpoint_is_rejected(session_factory) -> None:
    """旧版本执行者不得覆盖已经推进的 checkpoint。"""

    session, store = _create_store(session_factory)
    initial = _initial_state()
    store.create_run(initial, _created_event())
    store.save_checkpoint(
        replace(initial, checkpoint_version=1, step_index=1),
        [
            AgentEvent(
                id="event-2",
                run_id="run-1",
                sequence=2,
                event_type=AgentEventType.CHECKPOINT_SAVED,
            )
        ],
    )

    with pytest.raises(CheckpointConflictError, match="版本冲突"):
        store.save_checkpoint(
            replace(initial, checkpoint_version=3, step_index=3, state_data={"stale": True}),
            [
                AgentEvent(
                    id="event-3",
                    run_id="run-1",
                    sequence=3,
                    event_type=AgentEventType.CHECKPOINT_SAVED,
                )
            ],
        )
    session.close()


def test_cancel_request_is_visible_without_advancing_checkpoint(session_factory) -> None:
    """取消请求应独立持久化，并在恢复状态时立即可见。"""

    session, store = _create_store(session_factory)
    state = _initial_state()
    store.create_run(state, _created_event())
    requested_at = datetime(2026, 9, 2, 12, 2, tzinfo=UTC)

    store.request_cancel("run-1", requested_at)

    loaded = store.load_state("run-1")
    assert loaded.checkpoint_version == 0
    assert loaded.cancel_requested_at == requested_at
    session.close()


def test_run_cannot_be_read_from_another_workspace(session_factory) -> None:
    """Runtime 查询必须遵守工作空间租户隔离。"""

    session, store = _create_store(session_factory)
    store.create_run(_initial_state(), _created_event())
    session.add(WorkspaceModel(id="workspace-2", name="workspace-2"))
    session.commit()
    other = SQLAlchemyAgentRuntimeStore(session, "workspace-2")

    with pytest.raises(LookupError, match="不存在"):
        other.load_state("run-1")
    session.close()
