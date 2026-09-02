"""CreatorOS 最小自研 step-based Agent Runtime。"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Protocol
from uuid import uuid4

from creatoros.application.agent_runtime_ports import AgentRuntimeStore
from creatoros.domain.agent_runtime import (
    AgentBudget,
    AgentEvent,
    AgentEventType,
    AgentRunStatus,
    AgentState,
    AgentUsage,
    Artifact,
    JsonValue,
    ToolCall,
    ToolCallStatus,
)
from creatoros.domain.models import utc_now


@dataclass(frozen=True, slots=True)
class StepResult:
    """描述单个步骤产生的状态补丁、下一步骤和 Trace 事实。"""

    next_step: str | None
    state_updates: dict[str, JsonValue] = field(default_factory=dict)
    output_updates: dict[str, JsonValue] = field(default_factory=dict)
    usage: AgentUsage = field(default_factory=AgentUsage)
    tool_calls: tuple[ToolCall, ...] = ()
    artifacts: tuple[Artifact, ...] = ()


class AgentStep(Protocol):
    """定义可由最小 Runtime 执行的单一职责步骤。"""

    name: str

    async def run(self, state: AgentState) -> StepResult:
        """基于不可变状态快照执行并返回显式结果。"""

        ...


@dataclass(frozen=True, slots=True)
class AgentWorkflow:
    """声明版本化工作流及允许跳转的步骤集合。"""

    name: str
    version: str
    start_step: str
    steps: Mapping[str, AgentStep]

    def __post_init__(self) -> None:
        """在执行前拒绝空工作流和名称不一致的步骤注册。"""

        if not self.name.strip() or not self.version.strip():
            raise ValueError("工作流名称和版本不能为空")
        if self.start_step not in self.steps:
            raise ValueError("start_step 未在工作流中注册")
        for step_name, step in self.steps.items():
            if step_name != step.name:
                raise ValueError(f"步骤注册名与实现名不一致：{step_name}")


class AgentRuntime:
    """逐步执行工作流，并在每个完成步骤后原子保存 checkpoint。"""

    terminal_statuses = {
        AgentRunStatus.SUCCEEDED,
        AgentRunStatus.FAILED,
        AgentRunStatus.CANCELED,
        AgentRunStatus.TIMED_OUT,
        AgentRunStatus.BUDGET_EXCEEDED,
    }

    def __init__(
        self,
        store: AgentRuntimeStore,
        workflow: AgentWorkflow,
        *,
        now_factory: Callable[[], datetime] = utc_now,
        id_factory: Callable[[], str] = lambda: str(uuid4()),
    ) -> None:
        """注入存储、工作流、时钟和标识生成器以支持确定性测试。"""

        self.store = store
        self.workflow = workflow
        self._now_factory = now_factory
        self._id_factory = id_factory

    def create(
        self,
        *,
        thread_id: str,
        input_data: dict[str, JsonValue] | None = None,
        budget: AgentBudget | None = None,
        run_id: str | None = None,
    ) -> AgentState:
        """创建版本 0 checkpoint，尚不执行任何业务步骤。"""

        now = self._now()
        state = AgentState(
            run_id=run_id or self._id_factory(),
            thread_id=thread_id,
            workflow_name=self.workflow.name,
            workflow_version=self.workflow.version,
            next_step=self.workflow.start_step,
            input_data=input_data or {},
            budget=budget or AgentBudget(),
            created_at=now,
            updated_at=now,
        )
        event = AgentEvent(
            id=self._id_factory(),
            run_id=state.run_id,
            sequence=1,
            event_type=AgentEventType.RUN_CREATED,
            occurred_at=now,
            payload={
                "workflow_name": self.workflow.name,
                "workflow_version": self.workflow.version,
            },
        )
        self.store.create_run(state, event)
        return state

    async def run(self, run_id: str) -> AgentState:
        """从最新 checkpoint 连续执行，直到完成或步骤抛出异常。"""

        state = self.store.load_state(run_id)
        self._validate_workflow(state)
        if state.status in self.terminal_statuses:
            return state
        self._ensure_run_started(state)

        while state.next_step is not None:
            step_name = state.next_step
            step = self.workflow.steps.get(step_name)
            if step is None:
                raise ValueError(f"未注册的 Agent 步骤：{step_name}")
            attempt = self._next_attempt(state, step_name)
            self._record_step_start(state, step_name, attempt)
            try:
                result = await step.run(state)
                self._validate_result(result)
            except Exception as exc:
                self._record_step_failure(state, step_name, attempt, exc)
                raise
            state = self._checkpoint_step(state, step_name, attempt, result)
        return state

    def _ensure_run_started(self, state: AgentState) -> None:
        """仅在首次执行时追加一次 `run_started` 事件。"""

        events = self.store.list_events(state.run_id)
        if any(event.event_type is AgentEventType.RUN_STARTED for event in events):
            return
        self.store.append_events(
            state.run_id,
            [
                self._event(
                    state.run_id,
                    self._next_sequence(events),
                    AgentEventType.RUN_STARTED,
                    payload={"checkpoint_version": state.checkpoint_version},
                )
            ],
        )

    def _record_step_start(self, state: AgentState, step_name: str, attempt: int) -> None:
        """在调用步骤前持久化重试和开始事件，崩溃后仍可追踪。"""

        events = self.store.list_events(state.run_id)
        sequence = self._next_sequence(events)
        pending: list[AgentEvent] = []
        if attempt > 1:
            pending.append(
                self._event(
                    state.run_id,
                    sequence,
                    AgentEventType.RETRY_SCHEDULED,
                    step_id=step_name,
                    payload={
                        "attempt": attempt,
                        "checkpoint_version": state.checkpoint_version,
                    },
                )
            )
            sequence += 1
        pending.append(
            self._event(
                state.run_id,
                sequence,
                AgentEventType.STEP_STARTED,
                step_id=step_name,
                payload={
                    "attempt": attempt,
                    "checkpoint_version": state.checkpoint_version,
                },
            )
        )
        self.store.append_events(state.run_id, pending)

    def _record_step_failure(
        self,
        state: AgentState,
        step_name: str,
        attempt: int,
        error: Exception,
    ) -> None:
        """记录失败类型但不推进 checkpoint，使恢复仍从原步骤开始。"""

        events = self.store.list_events(state.run_id)
        self.store.append_events(
            state.run_id,
            [
                self._event(
                    state.run_id,
                    self._next_sequence(events),
                    AgentEventType.STEP_FAILED,
                    step_id=step_name,
                    payload={
                        "attempt": attempt,
                        "checkpoint_version": state.checkpoint_version,
                        "error_type": type(error).__name__,
                    },
                )
            ],
        )

    def _checkpoint_step(
        self,
        state: AgentState,
        step_name: str,
        attempt: int,
        result: StepResult,
    ) -> AgentState:
        """合并步骤结果，并把完成事件与下一 checkpoint 原子写入。"""

        now = self._now()
        succeeded = result.next_step is None
        usage = AgentUsage(
            steps=state.usage.steps + 1,
            tool_calls=state.usage.tool_calls + len(result.tool_calls),
            input_tokens=state.usage.input_tokens + result.usage.input_tokens,
            output_tokens=state.usage.output_tokens + result.usage.output_tokens,
            elapsed_ms=state.usage.elapsed_ms + result.usage.elapsed_ms,
            cost_usd=state.usage.cost_usd + result.usage.cost_usd,
        )
        next_state = replace(
            state,
            status=AgentRunStatus.SUCCEEDED if succeeded else AgentRunStatus.RUNNING,
            next_step=result.next_step,
            step_index=state.step_index + 1,
            checkpoint_version=state.checkpoint_version + 1,
            state_data={**state.state_data, **result.state_updates},
            output_data={**state.output_data, **result.output_updates},
            usage=usage,
            last_error=None,
            updated_at=now,
        )
        existing = self.store.list_events(state.run_id)
        sequence = self._next_sequence(existing)
        events: list[AgentEvent] = []
        for tool_call in result.tool_calls:
            event_type = (
                AgentEventType.TOOL_CALL_COMPLETED
                if tool_call.status is ToolCallStatus.SUCCEEDED
                else AgentEventType.TOOL_CALL_REQUESTED
            )
            events.append(
                self._event(
                    state.run_id,
                    sequence,
                    event_type,
                    step_id=step_name,
                    tool_call_id=tool_call.id,
                    payload={"tool_name": tool_call.tool_name, "status": tool_call.status.value},
                )
            )
            sequence += 1
        for artifact in result.artifacts:
            events.append(
                self._event(
                    state.run_id,
                    sequence,
                    AgentEventType.ARTIFACT_CREATED,
                    step_id=step_name,
                    artifact_id=artifact.id,
                    payload={"kind": artifact.kind.value, "name": artifact.name},
                )
            )
            sequence += 1
        events.append(
            self._event(
                state.run_id,
                sequence,
                AgentEventType.STEP_COMPLETED,
                step_id=step_name,
                payload={"attempt": attempt, "next_step": result.next_step},
            )
        )
        sequence += 1
        events.append(
            self._event(
                state.run_id,
                sequence,
                AgentEventType.CHECKPOINT_SAVED,
                step_id=step_name,
                payload={"checkpoint_version": next_state.checkpoint_version},
            )
        )
        sequence += 1
        if succeeded:
            events.append(
                self._event(
                    state.run_id,
                    sequence,
                    AgentEventType.RUN_SUCCEEDED,
                    payload={"checkpoint_version": next_state.checkpoint_version},
                )
            )
        self.store.save_checkpoint(
            next_state,
            events,
            tool_calls=result.tool_calls,
            artifacts=result.artifacts,
        )
        return next_state

    def _next_attempt(self, state: AgentState, step_name: str) -> int:
        """按当前 checkpoint 内该步骤的失败次数计算下一尝试序号。"""

        failures = sum(
            1
            for event in self.store.list_events(state.run_id)
            if event.event_type is AgentEventType.STEP_FAILED
            and event.step_id == step_name
            and event.payload.get("checkpoint_version") == state.checkpoint_version
        )
        return failures + 1

    def _validate_workflow(self, state: AgentState) -> None:
        """禁止使用其他工作流实现恢复同一 Run。"""

        if (
            state.workflow_name != self.workflow.name
            or state.workflow_version != self.workflow.version
        ):
            raise ValueError("Agent Run 与当前工作流名称或版本不匹配")

    def _validate_result(self, result: StepResult) -> None:
        """拒绝跳转到未注册步骤或关联到其他 Run 的结果。"""

        if result.next_step is not None and result.next_step not in self.workflow.steps:
            raise ValueError(f"步骤返回未注册的 next_step：{result.next_step}")

    def _event(
        self,
        run_id: str,
        sequence: int,
        event_type: AgentEventType,
        *,
        step_id: str | None = None,
        tool_call_id: str | None = None,
        artifact_id: str | None = None,
        payload: dict[str, JsonValue] | None = None,
    ) -> AgentEvent:
        """使用注入的时钟和标识工厂创建标准事件。"""

        return AgentEvent(
            id=self._id_factory(),
            run_id=run_id,
            sequence=sequence,
            event_type=event_type,
            occurred_at=self._now(),
            step_id=step_id,
            tool_call_id=tool_call_id,
            artifact_id=artifact_id,
            payload=payload or {},
        )

    @staticmethod
    def _next_sequence(events: list[AgentEvent]) -> int:
        """计算事件流的下一个严格递增序号。"""

        return events[-1].sequence + 1 if events else 1

    def _now(self) -> datetime:
        """读取并校验注入时钟返回带时区 datetime。"""

        value = self._now_factory()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Agent Runtime 时钟必须返回带时区 datetime")
        return value
