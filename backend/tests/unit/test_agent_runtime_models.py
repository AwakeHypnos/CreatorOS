"""Agent Runtime 领域契约测试。"""

from dataclasses import FrozenInstanceError
from datetime import datetime

import pytest

from creatoros.domain.agent_runtime import (
    AgentBudget,
    AgentEvent,
    AgentEventType,
    AgentRunStatus,
    AgentState,
    AgentUsage,
    Artifact,
    ArtifactKind,
    ToolCall,
)


def test_agent_state_keeps_recovery_coordinates_and_is_immutable() -> None:
    """状态快照应包含恢复坐标并禁止原地修改。"""

    state = AgentState(
        run_id="run-1",
        thread_id="thread-1",
        workflow_name="vertical-mvp",
        workflow_version="1",
        next_step="load_context",
        input_data={"topic": "AI 工程"},
    )

    assert state.status is AgentRunStatus.CREATED
    assert state.step_index == 0
    assert state.checkpoint_version == 0
    assert state.next_step == "load_context"
    assert state.created_at.tzinfo is not None
    with pytest.raises(FrozenInstanceError):
        state.step_index = 1  # type: ignore[misc]


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("max_steps", 0),
        ("max_tool_calls", -1),
        ("max_input_tokens", 0),
        ("max_output_tokens", -1),
        ("max_elapsed_seconds", 0),
        ("max_cost_usd", -0.1),
    ],
)
def test_agent_budget_rejects_non_positive_limits(field_name: str, value: float) -> None:
    """预算上限必须为正数，避免失效或含混的限制。"""

    values = {field_name: value}
    with pytest.raises(ValueError, match=field_name):
        AgentBudget(**values)  # type: ignore[arg-type]


def test_agent_usage_rejects_negative_counters() -> None:
    """已用预算不能通过负数绕过上限判定。"""

    with pytest.raises(ValueError, match="tool_calls"):
        AgentUsage(tool_calls=-1)


def test_agent_event_requires_positive_sequence_and_aware_time() -> None:
    """事件必须具有有效顺序和可比较的时区时间。"""

    with pytest.raises(ValueError, match="sequence"):
        AgentEvent(
            id="event-1",
            run_id="run-1",
            sequence=0,
            event_type=AgentEventType.RUN_CREATED,
        )
    with pytest.raises(ValueError, match="occurred_at"):
        AgentEvent(
            id="event-1",
            run_id="run-1",
            sequence=1,
            event_type=AgentEventType.RUN_CREATED,
            occurred_at=datetime(2026, 9, 2),
        )


def test_tool_call_requires_idempotency_key_and_positive_timeout() -> None:
    """Tool 调用必须可去重，并有明确的正数超时。"""

    with pytest.raises(ValueError, match="idempotency_key"):
        ToolCall(
            id="tool-1",
            run_id="run-1",
            step_id="generate",
            tool_name="generate_content",
            idempotency_key=" ",
        )
    with pytest.raises(ValueError, match="timeout_seconds"):
        ToolCall(
            id="tool-1",
            run_id="run-1",
            step_id="generate",
            tool_name="generate_content",
            idempotency_key="run-1:generate:1",
            timeout_seconds=0,
        )


def test_artifact_references_content_and_rejects_negative_size() -> None:
    """Artifact 只保存可追踪引用，并拒绝无效大小。"""

    artifact = Artifact(
        id="artifact-1",
        run_id="run-1",
        step_id="draft",
        kind=ArtifactKind.JSON,
        name="content-draft",
        locator="artifact://run-1/content-draft",
        media_type="application/json",
        size_bytes=128,
        sha256="a" * 64,
    )

    assert artifact.locator == "artifact://run-1/content-draft"
    assert not hasattr(artifact, "content")
    with pytest.raises(ValueError, match="size_bytes"):
        Artifact(
            id="artifact-2",
            run_id="run-1",
            step_id="draft",
            kind=ArtifactKind.FILE,
            name="invalid",
            locator="artifact://run-1/invalid",
            media_type="application/octet-stream",
            size_bytes=-1,
        )
