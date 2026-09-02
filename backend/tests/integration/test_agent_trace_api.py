"""Agent Runtime Trace HTTP API 集成测试。"""

from dataclasses import replace
from datetime import UTC, datetime

from creatoros.domain.agent_runtime import (
    AgentEvent,
    AgentEventType,
    AgentRunStatus,
    AgentState,
    Artifact,
    ArtifactKind,
    ToolCall,
    ToolCallStatus,
)
from creatoros.infrastructure.agent_runtime_repository import SQLAlchemyAgentRuntimeStore
from creatoros.infrastructure.repository import SQLAlchemyRepository


def _seed_trace(session_factory) -> None:
    """为 API 测试写入一条包含敏感字段的完整 Runtime Trace。"""

    session = session_factory()
    repository = SQLAlchemyRepository(session, "demo-workspace")
    repository.ensure_workspace()
    store = SQLAlchemyAgentRuntimeStore(session, "demo-workspace")
    now = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)
    initial = AgentState(
        run_id="run-trace-1",
        thread_id="thread-1",
        workflow_name="trace-workflow",
        workflow_version="1",
        next_step="inspect",
        input_data={
            "topic": "Trace",
            "api_token": "must-not-leak",
            "token_count": 42,
        },
        created_at=now,
        updated_at=now,
    )
    store.create_run(
        initial,
        AgentEvent(
            id="event-1",
            run_id=initial.run_id,
            sequence=1,
            event_type=AgentEventType.RUN_CREATED,
            occurred_at=now,
        ),
    )
    tool_call = ToolCall(
        id="tool-1",
        run_id=initial.run_id,
        step_id="inspect",
        tool_name="inspect_context",
        idempotency_key="run-trace-1:inspect:1",
        arguments={"authorization": "Bearer secret", "query": "safe"},
        status=ToolCallStatus.SUCCEEDED,
        result={"nested": {"cookie": "secret", "count": 1}},
        requested_at=now,
        started_at=now,
        completed_at=now,
    )
    artifact = Artifact(
        id="artifact-1",
        run_id=initial.run_id,
        step_id="inspect",
        kind=ArtifactKind.JSON,
        name="trace-output",
        locator="artifact://run-trace-1/output",
        media_type="application/json",
        size_bytes=10,
        sha256="a" * 64,
        metadata={"password": "secret", "source": "fixture"},
        created_at=now,
    )
    completed = replace(
        initial,
        status=AgentRunStatus.SUCCEEDED,
        next_step=None,
        step_index=1,
        checkpoint_version=1,
        output_data={"result": "ok"},
    )
    store.save_checkpoint(
        completed,
        [
            AgentEvent(
                id="event-2",
                run_id=initial.run_id,
                sequence=2,
                event_type=AgentEventType.TOOL_CALL_COMPLETED,
                step_id="inspect",
                tool_call_id=tool_call.id,
                payload={"secret_key": "hidden", "status": "succeeded"},
                occurred_at=now,
            ),
            AgentEvent(
                id="event-3",
                run_id=initial.run_id,
                sequence=3,
                event_type=AgentEventType.ARTIFACT_CREATED,
                step_id="inspect",
                artifact_id=artifact.id,
                occurred_at=now,
            ),
            AgentEvent(
                id="event-4",
                run_id=initial.run_id,
                sequence=4,
                event_type=AgentEventType.CHECKPOINT_SAVED,
                occurred_at=now,
            ),
        ],
        tool_calls=[tool_call],
        artifacts=[artifact],
    )
    session.close()


def test_trace_api_lists_runs_and_returns_redacted_facts(client, session_factory) -> None:
    """Trace API 应返回真实关联事实，并递归脱敏凭证字段。"""

    _seed_trace(session_factory)

    runs = client.get("/api/v1/agent-runs")
    trace = client.get("/api/v1/agent-runs/run-trace-1/trace")

    assert runs.status_code == 200
    assert runs.json()[0]["run_id"] == "run-trace-1"
    assert trace.status_code == 200
    payload = trace.json()
    assert payload["run"]["input_data"]["api_token"] == "[REDACTED]"
    assert payload["run"]["input_data"]["token_count"] == 42
    assert payload["run"]["budget"]["max_input_tokens"] == 100_000
    assert payload["run"]["usage"]["input_tokens"] == 0
    assert payload["events"][1]["payload"]["secret_key"] == "[REDACTED]"
    assert payload["tool_calls"][0]["arguments"]["authorization"] == "[REDACTED]"
    assert payload["tool_calls"][0]["result"]["nested"]["cookie"] == "[REDACTED]"
    assert payload["artifacts"][0]["metadata"]["password"] == "[REDACTED]"


def test_cancel_api_is_idempotent_and_visible_in_state(client, session_factory) -> None:
    """取消 API 应持久化请求时间，重复调用不会清除最早请求。"""

    _seed_trace(session_factory)

    first = client.post("/api/v1/agent-runs/run-trace-1/cancel")
    second = client.post("/api/v1/agent-runs/run-trace-1/cancel")

    assert first.status_code == 200
    assert first.json()["cancel_requested_at"] is not None
    assert second.json()["cancel_requested_at"] == first.json()["cancel_requested_at"]


def test_trace_api_enforces_tenant_and_limit_boundaries(client, session_factory) -> None:
    """Trace 查询不得跨租户，列表上限必须受控。"""

    _seed_trace(session_factory)

    hidden = client.get(
        "/api/v1/agent-runs/run-trace-1/trace",
        headers={"X-Workspace-Id": "other-workspace"},
    )
    invalid_limit = client.get("/api/v1/agent-runs?limit=0")

    assert hidden.status_code == 404
    assert invalid_limit.status_code == 422
