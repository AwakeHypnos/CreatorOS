"""CreatorOS 最小自研 step-based Agent Runtime。"""

import asyncio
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


@dataclass(frozen=True, slots=True)
class StepPolicy:
    """声明单个步骤的超时和最大尝试次数。"""

    timeout_seconds: float = 60.0
    max_attempts: int = 1

    def __post_init__(self) -> None:
        """拒绝无效超时和无限重试配置。"""

        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds 必须大于 0")
        if self.max_attempts <= 0:
            raise ValueError("max_attempts 必须大于 0")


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
    step_policies: Mapping[str, StepPolicy] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """在执行前拒绝空工作流和名称不一致的步骤注册。"""

        if not self.name.strip() or not self.version.strip():
            raise ValueError("工作流名称和版本不能为空")
        if self.start_step not in self.steps:
            raise ValueError("start_step 未在工作流中注册")
        for step_name, step in self.steps.items():
            if step_name != step.name:
                raise ValueError(f"步骤注册名与实现名不一致：{step_name}")
        unknown_policies = set(self.step_policies) - set(self.steps)
        if unknown_policies:
            raise ValueError(f"步骤策略引用未注册步骤：{', '.join(sorted(unknown_policies))}")

    def policy_for(self, step_name: str) -> StepPolicy:
        """返回步骤显式策略或安全默认策略。"""

        return self.step_policies.get(step_name, StepPolicy())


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
        monotonic_factory: Callable[[], float] | None = None,
    ) -> None:
        """注入存储、工作流、时钟和标识生成器以支持确定性测试。"""

        self.store = store
        self.workflow = workflow
        self._now_factory = now_factory
        self._id_factory = id_factory
        self._monotonic_factory = monotonic_factory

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
            state = self.store.load_state(run_id)
            if state.cancel_requested_at is not None:
                return self._checkpoint_terminal(
                    state,
                    AgentRunStatus.CANCELED,
                    AgentEventType.RUN_CANCELED,
                    "cancel_requested",
                )
            violation = self._budget_violation(state.usage, state.budget, before_step=True)
            if violation is not None:
                return self._checkpoint_terminal(
                    state,
                    AgentRunStatus.BUDGET_EXCEEDED,
                    AgentEventType.BUDGET_EXCEEDED,
                    violation,
                )
            if state.next_step is None:
                return state
            step_name = state.next_step
            step = self.workflow.steps.get(step_name)
            if step is None:
                raise ValueError(f"未注册的 Agent 步骤：{step_name}")
            policy = self.workflow.policy_for(step_name)
            failed_usage = AgentUsage()
            while True:
                refreshed = self.store.load_state(run_id)
                if refreshed.cancel_requested_at is not None:
                    return self._checkpoint_terminal(
                        state,
                        AgentRunStatus.CANCELED,
                        AgentEventType.RUN_CANCELED,
                        "cancel_requested",
                        usage=self._add_usage(state.usage, failed_usage),
                    )
                attempt = self._next_attempt(state, step_name)
                self._record_step_start(state, step_name, attempt)
                started_at = self._monotonic()
                try:
                    async with asyncio.timeout(policy.timeout_seconds):
                        result = await step.run(state)
                    self._validate_result(result)
                except Exception as exc:
                    elapsed_ms = self._elapsed_ms(started_at)
                    failed_usage = self._add_usage(
                        failed_usage,
                        AgentUsage(elapsed_ms=elapsed_ms),
                    )
                    self._record_step_failure(state, step_name, attempt, exc)
                    if attempt < policy.max_attempts:
                        continue
                    status = (
                        AgentRunStatus.TIMED_OUT
                        if isinstance(exc, TimeoutError)
                        else AgentRunStatus.FAILED
                    )
                    event_type = (
                        AgentEventType.RUN_TIMED_OUT
                        if status is AgentRunStatus.TIMED_OUT
                        else AgentEventType.RUN_FAILED
                    )
                    return self._checkpoint_terminal(
                        state,
                        status,
                        event_type,
                        type(exc).__name__,
                        usage=self._add_usage(state.usage, failed_usage),
                    )
                elapsed_ms = self._elapsed_ms(started_at)
                result_usage = self._add_usage(
                    result.usage,
                    AgentUsage(elapsed_ms=elapsed_ms),
                )
                usage_delta = self._add_usage(failed_usage, result_usage)
                state = self._checkpoint_step(
                    state,
                    step_name,
                    attempt,
                    result,
                    usage_delta,
                )
                break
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
        usage_delta: AgentUsage,
    ) -> AgentState:
        """合并步骤结果，并把完成事件与下一 checkpoint 原子写入。"""

        now = self._now()
        succeeded = result.next_step is None
        usage = self._add_usage(
            state.usage,
            AgentUsage(
                steps=1,
                tool_calls=len(result.tool_calls),
                input_tokens=usage_delta.input_tokens,
                output_tokens=usage_delta.output_tokens,
                elapsed_ms=usage_delta.elapsed_ms,
                cost_usd=usage_delta.cost_usd,
            ),
        )
        violation = self._budget_violation(usage, state.budget)
        next_state = replace(
            state,
            status=(
                AgentRunStatus.BUDGET_EXCEEDED
                if violation is not None
                else AgentRunStatus.SUCCEEDED
                if succeeded
                else AgentRunStatus.RUNNING
            ),
            next_step=None if violation is not None else result.next_step,
            step_index=state.step_index + 1,
            checkpoint_version=state.checkpoint_version + 1,
            state_data=(
                state.state_data
                if violation is not None
                else {**state.state_data, **result.state_updates}
            ),
            output_data=(
                state.output_data
                if violation is not None
                else {**state.output_data, **result.output_updates}
            ),
            usage=usage,
            last_error=violation,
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
        if violation is not None:
            events.append(
                self._event(
                    state.run_id,
                    sequence,
                    AgentEventType.BUDGET_EXCEEDED,
                    payload={
                        "checkpoint_version": next_state.checkpoint_version,
                        "reason": violation,
                    },
                )
            )
        elif succeeded:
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

    def _checkpoint_terminal(
        self,
        state: AgentState,
        status: AgentRunStatus,
        event_type: AgentEventType,
        reason: str,
        *,
        usage: AgentUsage | None = None,
    ) -> AgentState:
        """把取消、超时、失败或预算耗尽保存为可恢复的终止 checkpoint。"""

        next_state = replace(
            state,
            status=status,
            next_step=None,
            checkpoint_version=state.checkpoint_version + 1,
            usage=usage or state.usage,
            last_error=reason,
            updated_at=self._now(),
        )
        existing = self.store.list_events(state.run_id)
        sequence = self._next_sequence(existing)
        events = [
            self._event(
                state.run_id,
                sequence,
                AgentEventType.CHECKPOINT_SAVED,
                payload={"checkpoint_version": next_state.checkpoint_version},
            ),
            self._event(
                state.run_id,
                sequence + 1,
                event_type,
                payload={
                    "checkpoint_version": next_state.checkpoint_version,
                    "reason": reason,
                },
            ),
        ]
        self.store.save_checkpoint(next_state, events)
        return next_state

    @staticmethod
    def _add_usage(left: AgentUsage, right: AgentUsage) -> AgentUsage:
        """累加两个非负预算用量。"""

        return AgentUsage(
            steps=left.steps + right.steps,
            tool_calls=left.tool_calls + right.tool_calls,
            input_tokens=left.input_tokens + right.input_tokens,
            output_tokens=left.output_tokens + right.output_tokens,
            elapsed_ms=left.elapsed_ms + right.elapsed_ms,
            cost_usd=left.cost_usd + right.cost_usd,
        )

    @staticmethod
    def _budget_violation(
        usage: AgentUsage,
        budget: AgentBudget,
        *,
        before_step: bool = False,
    ) -> str | None:
        """按稳定顺序返回首个超出预算的原因代码。"""

        checks = (
            (
                usage.steps >= budget.max_steps
                if before_step
                else usage.steps > budget.max_steps,
                "max_steps",
            ),
            (
                usage.tool_calls >= budget.max_tool_calls
                if before_step
                else usage.tool_calls > budget.max_tool_calls,
                "max_tool_calls",
            ),
            (
                usage.input_tokens >= budget.max_input_tokens
                if before_step
                else usage.input_tokens > budget.max_input_tokens,
                "max_input_tokens",
            ),
            (
                usage.output_tokens >= budget.max_output_tokens
                if before_step
                else usage.output_tokens > budget.max_output_tokens,
                "max_output_tokens",
            ),
            (
                usage.elapsed_ms >= budget.max_elapsed_seconds * 1000
                if before_step
                else usage.elapsed_ms > budget.max_elapsed_seconds * 1000,
                "max_elapsed_seconds",
            ),
            (
                usage.cost_usd >= budget.max_cost_usd
                if before_step
                else usage.cost_usd > budget.max_cost_usd,
                "max_cost_usd",
            ),
        )
        return next((reason for exceeded, reason in checks if exceeded), None)

    def _monotonic(self) -> float:
        """读取单调时钟；未注入时使用事件循环时钟。"""

        if self._monotonic_factory is not None:
            return self._monotonic_factory()
        return asyncio.get_running_loop().time()

    def _elapsed_ms(self, started_at: float) -> int:
        """把单调时钟差转换为非负毫秒。"""

        return max(0, round((self._monotonic() - started_at) * 1000))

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
