"""最小 step-based Agent Runtime 集成测试。"""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from creatoros.application.agent_runtime import (
    AgentRuntime,
    AgentWorkflow,
    StepPolicy,
    StepResult,
)
from creatoros.domain.agent_runtime import (
    AgentBudget,
    AgentEventType,
    AgentRunStatus,
    AgentState,
    AgentUsage,
)
from creatoros.infrastructure.agent_runtime_repository import SQLAlchemyAgentRuntimeStore
from creatoros.infrastructure.database import AgentCheckpointModel, WorkspaceModel


class PatchStep:
    """测试用步骤：写入状态补丁并跳转到指定步骤。"""

    def __init__(self, name: str, next_step: str | None, key: str) -> None:
        """保存步骤名称、跳转目标和写入字段。"""

        self.name = name
        self.next_step = next_step
        self.key = key

    async def run(self, state: AgentState) -> StepResult:
        """返回可预测的状态补丁。"""

        return StepResult(next_step=self.next_step, state_updates={self.key: True})


class WorkerCrash(BaseException):
    """模拟 Runtime 无法捕获并落终态的 Worker 进程中断。"""


class CrashOnceStep:
    """测试用步骤：首次模拟 Worker 中断，第二次成功。"""

    name = "unstable"

    def __init__(self) -> None:
        """初始化调用次数。"""

        self.calls = 0

    async def run(self, state: AgentState) -> StepResult:
        """首次抛错，恢复后的下一次调用返回成功。"""

        self.calls += 1
        if self.calls == 1:
            raise WorkerCrash("模拟 Worker 中断")
        return StepResult(next_step=None, output_updates={"recovered": True})


class RetryOnceStep:
    """测试用步骤：首次失败后由 Runtime 自动重试。"""

    name = "retryable"

    def __init__(self) -> None:
        """初始化调用次数。"""

        self.calls = 0

    async def run(self, state: AgentState) -> StepResult:
        """首次抛出普通异常，第二次成功。"""

        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("暂时失败")
        return StepResult(next_step=None, output_updates={"retried": True})


class TimeoutStep:
    """测试用步骤：执行时间超过策略上限。"""

    name = "timeout"

    async def run(self, state: AgentState) -> StepResult:
        """等待足够长时间以触发 asyncio timeout。"""

        await asyncio.sleep(0.05)
        return StepResult(next_step=None)


class CountingStep:
    """测试用步骤：记录是否被 Runtime 调用。"""

    def __init__(self, name: str, next_step: str | None) -> None:
        """保存名称、跳转和调用次数。"""

        self.name = name
        self.next_step = next_step
        self.calls = 0

    async def run(self, state: AgentState) -> StepResult:
        """递增调用次数并返回下一步骤。"""

        self.calls += 1
        return StepResult(next_step=self.next_step, state_updates={self.name: True})


class TokenStep:
    """测试用步骤：返回超过输入 Token 预算的用量。"""

    name = "token"

    async def run(self, state: AgentState) -> StepResult:
        """模拟模型已经消耗 11 个输入 Token。"""

        return StepResult(
            next_step=None,
            output_updates={"should_not_publish": True},
            usage=AgentUsage(input_tokens=11),
        )


class AdvancingClock:
    """每次读取都前进一毫秒的确定性测试时钟。"""

    def __init__(self) -> None:
        """设置固定起始时间。"""

        self.current = datetime(2026, 9, 2, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        """返回当前时间并为下一次读取前进。"""

        value = self.current
        self.current += timedelta(milliseconds=1)
        return value


def _runtime(session_factory, workflow: AgentWorkflow):
    """创建使用真实 SQLAlchemy 存储的测试 Runtime。"""

    session = session_factory()
    session.add(WorkspaceModel(id="workspace-1", name="workspace-1"))
    session.commit()
    store = SQLAlchemyAgentRuntimeStore(session, "workspace-1")
    identifiers = (f"id-{index}" for index in range(1, 100))
    runtime = AgentRuntime(
        store,
        workflow,
        now_factory=AdvancingClock(),
        id_factory=lambda: next(identifiers),
    )
    return session, store, runtime


@pytest.mark.asyncio
async def test_runtime_persists_checkpoint_after_every_step(session_factory) -> None:
    """两步工作流必须产生初始 checkpoint 和两个步骤 checkpoint。"""

    workflow = AgentWorkflow(
        name="two-steps",
        version="1",
        start_step="load",
        steps={
            "load": PatchStep("load", "finish", "loaded"),
            "finish": PatchStep("finish", None, "finished"),
        },
    )
    session, store, runtime = _runtime(session_factory, workflow)
    initial = runtime.create(thread_id="thread-1", run_id="run-1")

    result = await runtime.run(initial.run_id)

    assert result.status is AgentRunStatus.SUCCEEDED
    assert result.step_index == 2
    assert result.checkpoint_version == 2
    assert result.state_data == {"loaded": True, "finished": True}
    checkpoint_count = session.scalar(
        select(func.count()).select_from(AgentCheckpointModel).where(
            AgentCheckpointModel.run_id == "run-1"
        )
    )
    assert checkpoint_count == 3
    assert [
        event.payload["checkpoint_version"]
        for event in store.list_events("run-1")
        if event.event_type is AgentEventType.CHECKPOINT_SAVED
    ] == [1, 2]
    session.close()


@pytest.mark.asyncio
async def test_runtime_resumes_worker_crash_from_last_checkpoint(session_factory) -> None:
    """Worker 进程中断不能推进 checkpoint，再次运行应从同一步恢复。"""

    step = CrashOnceStep()
    workflow = AgentWorkflow(
        name="recoverable",
        version="1",
        start_step=step.name,
        steps={step.name: step},
    )
    session, store, runtime = _runtime(session_factory, workflow)
    runtime.create(thread_id="thread-1", run_id="run-1")

    with pytest.raises(WorkerCrash, match="Worker 中断"):
        await runtime.run("run-1")

    failed_state = store.load_state("run-1")
    assert failed_state.checkpoint_version == 0
    assert failed_state.next_step == "unstable"

    recovered = await runtime.run("run-1")

    assert recovered.status is AgentRunStatus.SUCCEEDED
    assert recovered.checkpoint_version == 1
    assert recovered.output_data == {"recovered": True}
    event_types = [event.event_type for event in store.list_events("run-1")]
    assert event_types.count(AgentEventType.STEP_STARTED) == 2
    session.close()


@pytest.mark.asyncio
async def test_runtime_retries_step_with_explicit_policy(session_factory) -> None:
    """普通步骤异常应按显式次数重试，并记录重试事件。"""

    step = RetryOnceStep()
    workflow = AgentWorkflow(
        name="retry",
        version="1",
        start_step=step.name,
        steps={step.name: step},
        step_policies={step.name: StepPolicy(max_attempts=2)},
    )
    session, store, runtime = _runtime(session_factory, workflow)
    runtime.create(thread_id="thread-1", run_id="run-1")

    result = await runtime.run("run-1")

    assert result.status is AgentRunStatus.SUCCEEDED
    assert result.output_data == {"retried": True}
    event_types = [event.event_type for event in store.list_events("run-1")]
    assert event_types.count(AgentEventType.STEP_FAILED) == 1
    assert event_types.count(AgentEventType.RETRY_SCHEDULED) == 1
    session.close()


@pytest.mark.asyncio
async def test_runtime_times_out_after_retry_limit(session_factory) -> None:
    """步骤连续超时达到上限后必须保存 timed_out 终止 checkpoint。"""

    step = TimeoutStep()
    workflow = AgentWorkflow(
        name="timeout",
        version="1",
        start_step=step.name,
        steps={step.name: step},
        step_policies={step.name: StepPolicy(timeout_seconds=0.001, max_attempts=2)},
    )
    session, store, runtime = _runtime(session_factory, workflow)
    runtime.create(thread_id="thread-1", run_id="run-1")

    result = await runtime.run("run-1")

    assert result.status is AgentRunStatus.TIMED_OUT
    assert result.last_error == "TimeoutError"
    assert result.checkpoint_version == 1
    event_types = [event.event_type for event in store.list_events("run-1")]
    assert event_types.count(AgentEventType.STEP_FAILED) == 2
    assert AgentEventType.RUN_TIMED_OUT in event_types
    session.close()


@pytest.mark.asyncio
async def test_runtime_honors_persisted_cancel_before_step(session_factory) -> None:
    """已持久化取消请求必须在步骤边界阻止业务步骤执行。"""

    step = CountingStep("work", None)
    workflow = AgentWorkflow(
        name="cancel",
        version="1",
        start_step=step.name,
        steps={step.name: step},
    )
    session, store, runtime = _runtime(session_factory, workflow)
    runtime.create(thread_id="thread-1", run_id="run-1")
    store.request_cancel("run-1", datetime(2026, 9, 2, 12, 1, tzinfo=UTC))

    result = await runtime.run("run-1")

    assert result.status is AgentRunStatus.CANCELED
    assert step.calls == 0
    assert AgentEventType.RUN_CANCELED in {
        event.event_type for event in store.list_events("run-1")
    }
    session.close()


@pytest.mark.asyncio
async def test_runtime_stops_before_step_when_step_budget_is_exhausted(session_factory) -> None:
    """步骤预算用尽后不得调用下一步骤。"""

    first = CountingStep("first", "second")
    second = CountingStep("second", None)
    workflow = AgentWorkflow(
        name="step-budget",
        version="1",
        start_step=first.name,
        steps={first.name: first, second.name: second},
    )
    session, _, runtime = _runtime(session_factory, workflow)
    runtime.create(
        thread_id="thread-1",
        run_id="run-1",
        budget=AgentBudget(max_steps=1),
    )

    result = await runtime.run("run-1")

    assert result.status is AgentRunStatus.BUDGET_EXCEEDED
    assert result.step_index == 1
    assert result.state_data == {"first": True}
    assert first.calls == 1
    assert second.calls == 0
    session.close()


@pytest.mark.asyncio
async def test_runtime_rejects_outputs_that_exceed_token_budget(session_factory) -> None:
    """步骤执行后超出 Token 预算时应记录用量但不发布输出补丁。"""

    step = TokenStep()
    workflow = AgentWorkflow(
        name="token-budget",
        version="1",
        start_step=step.name,
        steps={step.name: step},
    )
    session, _, runtime = _runtime(session_factory, workflow)
    runtime.create(
        thread_id="thread-1",
        run_id="run-1",
        budget=AgentBudget(max_input_tokens=10),
    )

    result = await runtime.run("run-1")

    assert result.status is AgentRunStatus.BUDGET_EXCEEDED
    assert result.last_error == "max_input_tokens"
    assert result.usage.input_tokens == 11
    assert result.output_data == {}
    session.close()


def test_workflow_rejects_mismatched_step_registration() -> None:
    """步骤注册名与实现名不一致时必须在运行前失败。"""

    with pytest.raises(ValueError, match="不一致"):
        AgentWorkflow(
            name="invalid",
            version="1",
            start_step="registered-name",
            steps={"registered-name": PatchStep("actual-name", None, "done")},
        )
