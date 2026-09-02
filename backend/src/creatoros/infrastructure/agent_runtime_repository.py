"""Agent Runtime 应用端口的 SQLAlchemy 持久化实现。"""

from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from creatoros.application.agent_runtime_ports import CheckpointConflictError
from creatoros.domain.agent_runtime import (
    AgentBudget,
    AgentEvent,
    AgentEventType,
    AgentRunStatus,
    AgentState,
    AgentUsage,
    Artifact,
    ArtifactKind,
    JsonValue,
    ToolCall,
    ToolCallStatus,
)
from creatoros.infrastructure.database import (
    AgentArtifactModel,
    AgentCheckpointModel,
    AgentEventRecordModel,
    AgentRunModel,
    AgentToolCallModel,
)


class SQLAlchemyAgentRuntimeStore:
    """以显式租户过滤和乐观版本控制保存 Runtime 事实。"""

    def __init__(self, session: Session, workspace_id: str) -> None:
        """绑定请求会话和不可由 Agent 覆盖的工作空间。"""

        self.session = session
        self.workspace_id = workspace_id
        self._set_tenant_context()

    def create_run(self, state: AgentState, event: AgentEvent) -> None:
        """原子创建 Run、初始 checkpoint 和 `run_created` 事件。"""

        if state.checkpoint_version != 0:
            raise ValueError("新 Run 的 checkpoint_version 必须为 0")
        if event.run_id != state.run_id or event.sequence != 1:
            raise ValueError("新 Run 的首个事件必须属于当前 Run 且 sequence 为 1")
        if event.event_type is not AgentEventType.RUN_CREATED:
            raise ValueError("新 Run 的首个事件必须为 run_created")
        if self.session.get(AgentRunModel, state.run_id) is not None:
            raise CheckpointConflictError("Agent Run 已存在")

        try:
            self.session.add(self._new_run_model(state))
            self.session.add(self._new_checkpoint_model(state))
            self.session.add(self._new_event_model(event))
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    def load_state(self, run_id: str) -> AgentState:
        """从最新 checkpoint 恢复状态，并叠加独立持久化的取消请求。"""

        run = self._owned_run(run_id)
        checkpoint = self.session.scalar(
            select(AgentCheckpointModel).where(
                AgentCheckpointModel.workspace_id == self.workspace_id,
                AgentCheckpointModel.run_id == run_id,
                AgentCheckpointModel.version == run.checkpoint_version,
            )
        )
        if checkpoint is None:
            raise LookupError("Agent checkpoint 不存在")
        state = _state_from_snapshot(checkpoint.snapshot_json)
        return replace(
            state,
            cancel_requested_at=_aware_or_none(run.cancel_requested_at),
            updated_at=_aware(run.updated_at),
        )

    def list_states(self, limit: int = 20) -> list[AgentState]:
        """按更新时间倒序返回当前租户的最新 checkpoint 状态。"""

        if not 1 <= limit <= 100:
            raise ValueError("limit 必须在 1 到 100 之间")
        runs = list(
            self.session.scalars(
                select(AgentRunModel)
                .where(AgentRunModel.workspace_id == self.workspace_id)
                .order_by(AgentRunModel.updated_at.desc())
                .limit(limit)
            )
        )
        states: list[AgentState] = []
        for run in runs:
            checkpoint = self._checkpoint(run.id, run.checkpoint_version)
            state = _state_from_snapshot(checkpoint.snapshot_json)
            states.append(
                replace(
                    state,
                    cancel_requested_at=_aware_or_none(run.cancel_requested_at),
                    updated_at=_aware(run.updated_at),
                )
            )
        return states

    def save_checkpoint(
        self,
        state: AgentState,
        events: Sequence[AgentEvent],
        *,
        tool_calls: Sequence[ToolCall] = (),
        artifacts: Sequence[Artifact] = (),
    ) -> None:
        """以乐观版本控制原子推进 checkpoint 和关联 Trace 数据。"""

        run = self._locked_owned_run(state.run_id)
        snapshot = _state_to_snapshot(state)
        if run.checkpoint_version == state.checkpoint_version:
            checkpoint = self._checkpoint(state.run_id, state.checkpoint_version)
            if checkpoint.snapshot_json == snapshot:
                return
            raise CheckpointConflictError("相同 checkpoint 版本包含不同状态")
        if run.checkpoint_version + 1 != state.checkpoint_version:
            raise CheckpointConflictError(
                f"checkpoint 版本冲突：当前 {run.checkpoint_version}，"
                f"待保存 {state.checkpoint_version}"
            )
        self._validate_run_links(state.run_id, events, tool_calls, artifacts)

        try:
            for tool_call in tool_calls:
                self._upsert_tool_call(tool_call)
            for artifact in artifacts:
                self._add_artifact(artifact)
            self._append_event_models(state.run_id, events)
            self.session.add(self._new_checkpoint_model(state))
            self._update_run_model(run, state)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    def append_events(self, run_id: str, events: Sequence[AgentEvent]) -> None:
        """原子追加不推进 checkpoint 的有序事件批次。"""

        self._owned_run(run_id)
        self._validate_run_links(run_id, events, (), ())
        try:
            self._append_event_models(run_id, events)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    def request_cancel(self, run_id: str, requested_at: datetime) -> None:
        """幂等记录最早一次取消请求时间。"""

        if requested_at.tzinfo is None or requested_at.utcoffset() is None:
            raise ValueError("requested_at 必须包含时区")
        run = self._locked_owned_run(run_id)
        if run.cancel_requested_at is None:
            run.cancel_requested_at = requested_at
            run.updated_at = requested_at
            self.session.commit()

    def list_events(self, run_id: str) -> list[AgentEvent]:
        """按 sequence 返回当前租户 Run 的事件流。"""

        self._owned_run(run_id)
        rows = self.session.scalars(
            select(AgentEventRecordModel)
            .where(
                AgentEventRecordModel.workspace_id == self.workspace_id,
                AgentEventRecordModel.run_id == run_id,
            )
            .order_by(AgentEventRecordModel.sequence)
        )
        return [
            AgentEvent(
                id=row.id,
                run_id=row.run_id,
                sequence=row.sequence,
                event_type=AgentEventType(row.event_type),
                occurred_at=_aware(row.occurred_at),
                step_id=row.step_id,
                tool_call_id=row.tool_call_id,
                artifact_id=row.artifact_id,
                payload=cast(dict[str, JsonValue], row.payload_json),
            )
            for row in rows
        ]

    def list_tool_calls(self, run_id: str) -> list[ToolCall]:
        """按请求时间返回当前租户 Run 的 Tool 调用。"""

        self._owned_run(run_id)
        rows = self.session.scalars(
            select(AgentToolCallModel)
            .where(
                AgentToolCallModel.workspace_id == self.workspace_id,
                AgentToolCallModel.run_id == run_id,
            )
            .order_by(AgentToolCallModel.requested_at)
        )
        return [
            ToolCall(
                id=row.id,
                run_id=row.run_id,
                step_id=row.step_id,
                tool_name=row.tool_name,
                idempotency_key=row.idempotency_key,
                arguments=cast(dict[str, JsonValue], row.arguments_json),
                status=ToolCallStatus(row.status),
                attempt=row.attempt,
                timeout_seconds=row.timeout_seconds,
                result=cast(dict[str, JsonValue] | None, row.result_json),
                error_code=row.error_code,
                error_message=row.error_message,
                requested_at=_aware(row.requested_at),
                started_at=_aware_or_none(row.started_at),
                completed_at=_aware_or_none(row.completed_at),
            )
            for row in rows
        ]

    def list_artifacts(self, run_id: str) -> list[Artifact]:
        """按创建时间返回当前租户 Run 的 Artifact 引用。"""

        self._owned_run(run_id)
        rows = self.session.scalars(
            select(AgentArtifactModel)
            .where(
                AgentArtifactModel.workspace_id == self.workspace_id,
                AgentArtifactModel.run_id == run_id,
            )
            .order_by(AgentArtifactModel.created_at)
        )
        return [
            Artifact(
                id=row.id,
                run_id=row.run_id,
                step_id=row.step_id,
                kind=ArtifactKind(row.kind),
                name=row.name,
                locator=row.locator,
                media_type=row.media_type,
                size_bytes=row.size_bytes,
                sha256=row.sha256,
                metadata=cast(dict[str, JsonValue], row.metadata_json),
                created_at=_aware(row.created_at),
            )
            for row in rows
        ]

    def _new_run_model(self, state: AgentState) -> AgentRunModel:
        """把领域状态映射为当前状态查询模型。"""

        return AgentRunModel(
            id=state.run_id,
            workspace_id=self.workspace_id,
            thread_id=state.thread_id,
            workflow_name=state.workflow_name,
            workflow_version=state.workflow_version,
            status=state.status.value,
            next_step=state.next_step,
            step_index=state.step_index,
            checkpoint_version=state.checkpoint_version,
            input_json=state.input_data,
            state_json=state.state_data,
            output_json=state.output_data,
            budget_json=asdict(state.budget),
            usage_json=asdict(state.usage),
            cancel_requested_at=state.cancel_requested_at,
            last_error=state.last_error,
            created_at=state.created_at,
            updated_at=state.updated_at,
        )

    def _update_run_model(self, run: AgentRunModel, state: AgentState) -> None:
        """同步 Run 的可查询投影，checkpoint 仍保存完整事实。"""

        run.status = state.status.value
        run.next_step = state.next_step
        run.step_index = state.step_index
        run.checkpoint_version = state.checkpoint_version
        run.input_json = state.input_data
        run.state_json = state.state_data
        run.output_json = state.output_data
        run.budget_json = asdict(state.budget)
        run.usage_json = asdict(state.usage)
        run.cancel_requested_at = state.cancel_requested_at
        run.last_error = state.last_error
        run.updated_at = state.updated_at

    def _new_checkpoint_model(self, state: AgentState) -> AgentCheckpointModel:
        """创建带完整状态快照的 checkpoint 行。"""

        return AgentCheckpointModel(
            id=str(uuid4()),
            workspace_id=self.workspace_id,
            run_id=state.run_id,
            version=state.checkpoint_version,
            step_index=state.step_index,
            next_step=state.next_step,
            status=state.status.value,
            snapshot_json=_state_to_snapshot(state),
            created_at=state.updated_at,
        )

    def _new_event_model(self, event: AgentEvent) -> AgentEventRecordModel:
        """创建不可变事件记录。"""

        return AgentEventRecordModel(
            id=event.id,
            workspace_id=self.workspace_id,
            run_id=event.run_id,
            sequence=event.sequence,
            event_type=event.event_type.value,
            step_id=event.step_id,
            tool_call_id=event.tool_call_id,
            artifact_id=event.artifact_id,
            payload_json=event.payload,
            occurred_at=event.occurred_at,
        )

    def _append_event_models(self, run_id: str, events: Sequence[AgentEvent]) -> None:
        """校验 Run 内连续序号后暂存事件批次。"""

        if not events:
            return
        current = self.session.scalar(
            select(func.max(AgentEventRecordModel.sequence)).where(
                AgentEventRecordModel.workspace_id == self.workspace_id,
                AgentEventRecordModel.run_id == run_id,
            )
        )
        expected = (current or 0) + 1
        for event in events:
            if event.sequence != expected:
                raise CheckpointConflictError(
                    f"事件序号不连续：期望 {expected}，实际 {event.sequence}"
                )
            self.session.add(self._new_event_model(event))
            expected += 1

    def _upsert_tool_call(self, tool_call: ToolCall) -> None:
        """按幂等键创建或推进同一 Tool 调用记录。"""

        model = self.session.scalar(
            select(AgentToolCallModel).where(
                AgentToolCallModel.workspace_id == self.workspace_id,
                AgentToolCallModel.idempotency_key == tool_call.idempotency_key,
            )
        )
        if model is None:
            self.session.add(
                AgentToolCallModel(
                    id=tool_call.id,
                    workspace_id=self.workspace_id,
                    run_id=tool_call.run_id,
                    step_id=tool_call.step_id,
                    tool_name=tool_call.tool_name,
                    idempotency_key=tool_call.idempotency_key,
                    arguments_json=tool_call.arguments,
                    status=tool_call.status.value,
                    attempt=tool_call.attempt,
                    timeout_seconds=tool_call.timeout_seconds,
                    result_json=tool_call.result,
                    error_code=tool_call.error_code,
                    error_message=tool_call.error_message,
                    requested_at=tool_call.requested_at,
                    started_at=tool_call.started_at,
                    completed_at=tool_call.completed_at,
                )
            )
            return
        if model.id != tool_call.id or model.run_id != tool_call.run_id:
            raise CheckpointConflictError("Tool 幂等键已被其他调用占用")
        model.status = tool_call.status.value
        model.attempt = tool_call.attempt
        model.result_json = tool_call.result
        model.error_code = tool_call.error_code
        model.error_message = tool_call.error_message
        model.started_at = tool_call.started_at
        model.completed_at = tool_call.completed_at

    def _add_artifact(self, artifact: Artifact) -> None:
        """幂等保存不可变 Artifact 引用。"""

        model = self.session.get(AgentArtifactModel, artifact.id)
        if model is None:
            self.session.add(
                AgentArtifactModel(
                    id=artifact.id,
                    workspace_id=self.workspace_id,
                    run_id=artifact.run_id,
                    step_id=artifact.step_id,
                    kind=artifact.kind.value,
                    name=artifact.name,
                    locator=artifact.locator,
                    media_type=artifact.media_type,
                    size_bytes=artifact.size_bytes,
                    sha256=artifact.sha256,
                    metadata_json=artifact.metadata,
                    created_at=artifact.created_at,
                )
            )
            return
        if (
            model.workspace_id != self.workspace_id
            or model.run_id != artifact.run_id
            or model.locator != artifact.locator
            or model.sha256 != artifact.sha256
        ):
            raise CheckpointConflictError("Artifact 标识已对应其他内容")

    @staticmethod
    def _validate_run_links(
        run_id: str,
        events: Sequence[AgentEvent],
        tool_calls: Sequence[ToolCall],
        artifacts: Sequence[Artifact],
    ) -> None:
        """拒绝把其他 Run 的 Trace 事实写入当前 checkpoint。"""

        if (
            any(item.run_id != run_id for item in events)
            or any(item.run_id != run_id for item in tool_calls)
            or any(item.run_id != run_id for item in artifacts)
        ):
            raise ValueError("checkpoint 关联对象必须属于同一 Agent Run")

    def _checkpoint(self, run_id: str, version: int) -> AgentCheckpointModel:
        """读取当前租户指定版本的 checkpoint。"""

        checkpoint = self.session.scalar(
            select(AgentCheckpointModel).where(
                AgentCheckpointModel.workspace_id == self.workspace_id,
                AgentCheckpointModel.run_id == run_id,
                AgentCheckpointModel.version == version,
            )
        )
        if checkpoint is None:
            raise LookupError("Agent checkpoint 不存在")
        return checkpoint

    def _owned_run(self, run_id: str) -> AgentRunModel:
        """读取 Run 并强制校验工作空间所有权。"""

        run = self.session.scalar(
            select(AgentRunModel).where(
                AgentRunModel.id == run_id,
                AgentRunModel.workspace_id == self.workspace_id,
            )
        )
        if run is None:
            raise LookupError("Agent Run 不存在")
        return run

    def _locked_owned_run(self, run_id: str) -> AgentRunModel:
        """锁定当前租户 Run，避免并发推进同一 checkpoint。"""

        run = self.session.scalar(
            select(AgentRunModel)
            .where(
                AgentRunModel.id == run_id,
                AgentRunModel.workspace_id == self.workspace_id,
            )
            .with_for_update()
        )
        if run is None:
            raise LookupError("Agent Run 不存在")
        return run

    def _set_tenant_context(self) -> None:
        """在 PostgreSQL 事务中设置 RLS 使用的工作空间上下文。"""

        if self.session.bind is not None and self.session.bind.dialect.name == "postgresql":
            self.session.execute(
                text("SELECT set_config('app.current_workspace_id', :workspace_id, true)"),
                {"workspace_id": self.workspace_id},
            )


def _state_to_snapshot(state: AgentState) -> dict[str, Any]:
    """把 AgentState 转换为显式版本化的 JSON checkpoint。"""

    return {
        "schema_version": 1,
        "run_id": state.run_id,
        "thread_id": state.thread_id,
        "workflow_name": state.workflow_name,
        "workflow_version": state.workflow_version,
        "status": state.status.value,
        "next_step": state.next_step,
        "step_index": state.step_index,
        "checkpoint_version": state.checkpoint_version,
        "input_data": state.input_data,
        "state_data": state.state_data,
        "output_data": state.output_data,
        "budget": asdict(state.budget),
        "usage": asdict(state.usage),
        "cancel_requested_at": (
            state.cancel_requested_at.isoformat() if state.cancel_requested_at else None
        ),
        "last_error": state.last_error,
        "created_at": state.created_at.isoformat(),
        "updated_at": state.updated_at.isoformat(),
    }


def _state_from_snapshot(snapshot: dict[str, Any]) -> AgentState:
    """校验 Schema 版本并从 JSON checkpoint 恢复领域状态。"""

    if snapshot.get("schema_version") != 1:
        raise ValueError("不支持的 Agent checkpoint Schema 版本")
    return AgentState(
        run_id=str(snapshot["run_id"]),
        thread_id=str(snapshot["thread_id"]),
        workflow_name=str(snapshot["workflow_name"]),
        workflow_version=str(snapshot["workflow_version"]),
        status=AgentRunStatus(str(snapshot["status"])),
        next_step=cast(str | None, snapshot["next_step"]),
        step_index=int(snapshot["step_index"]),
        checkpoint_version=int(snapshot["checkpoint_version"]),
        input_data=cast(dict[str, JsonValue], snapshot["input_data"]),
        state_data=cast(dict[str, JsonValue], snapshot["state_data"]),
        output_data=cast(dict[str, JsonValue], snapshot["output_data"]),
        budget=AgentBudget(**cast(dict[str, Any], snapshot["budget"])),
        usage=AgentUsage(**cast(dict[str, Any], snapshot["usage"])),
        cancel_requested_at=_datetime_or_none(snapshot["cancel_requested_at"]),
        last_error=cast(str | None, snapshot["last_error"]),
        created_at=datetime.fromisoformat(str(snapshot["created_at"])),
        updated_at=datetime.fromisoformat(str(snapshot["updated_at"])),
    )


def _datetime_or_none(value: Any) -> datetime | None:
    """把可空 ISO 时间转换为领域时间。"""

    return datetime.fromisoformat(str(value)) if value is not None else None


def _aware(value: datetime) -> datetime:
    """补齐 SQLite 丢失的 UTC 时区，保持领域时间约束。"""

    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _aware_or_none(value: datetime | None) -> datetime | None:
    """把可空数据库时间统一为带时区时间。"""

    return _aware(value) if value is not None else None
