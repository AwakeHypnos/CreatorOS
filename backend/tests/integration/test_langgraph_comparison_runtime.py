"""LangGraph 对照 Runtime 集成测试。"""

from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("langgraph", reason="需要 comparison 依赖组")

from creatoros.application.agent_runtime import AgentWorkflow, StepResult
from creatoros.domain.agent_runtime import AgentBudget, AgentRunStatus, AgentState
from creatoros.infrastructure.langgraph_comparison import LangGraphComparisonRuntime


class PatchStep:
    """测试用步骤：写入状态补丁并跳转到指定步骤。"""

    def __init__(self, name: str, next_step: str | None, key: str) -> None:
        """保存步骤名称、跳转目标和状态字段。"""

        self.name = name
        self.next_step = next_step
        self.key = key

    async def run(self, state: AgentState) -> StepResult:
        """返回可预测的状态补丁。"""

        return StepResult(next_step=self.next_step, state_updates={self.key: True})


class WorkerCrash(BaseException):
    """模拟 LangGraph 节点内无法捕获的 Worker 中断。"""


class CrashOnceStep:
    """首次中断、恢复后成功的对照步骤。"""

    name = "unstable"

    def __init__(self) -> None:
        """初始化节点调用次数。"""

        self.calls = 0

    async def run(self, state: AgentState) -> StepResult:
        """首次模拟进程中断，第二次返回恢复结果。"""

        self.calls += 1
        if self.calls == 1:
            raise WorkerCrash("模拟 Worker 中断")
        return StepResult(next_step=None, output_updates={"recovered": True})


class CountingStep:
    """记录预算控制是否阻止步骤执行。"""

    def __init__(self, name: str, next_step: str | None) -> None:
        """保存节点名称和跳转目标。"""

        self.name = name
        self.next_step = next_step
        self.calls = 0

    async def run(self, state: AgentState) -> StepResult:
        """记录调用并返回下一步。"""

        self.calls += 1
        return StepResult(next_step=self.next_step, state_updates={self.name: True})


class AdvancingClock:
    """为领域 checkpoint 提供确定性带时区时间。"""

    def __init__(self) -> None:
        """设置固定起始时刻。"""

        self.current = datetime(2026, 9, 3, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        """返回当前值并前进一毫秒。"""

        value = self.current
        self.current += timedelta(milliseconds=1)
        return value


@pytest.mark.asyncio
async def test_langgraph_comparator_preserves_domain_checkpoint_semantics() -> None:
    """顺序图必须得到与自研 Runtime 相同的领域 checkpoint 坐标。"""

    workflow = AgentWorkflow(
        name="two-steps",
        version="1",
        start_step="load",
        steps={
            "load": PatchStep("load", "finish", "loaded"),
            "finish": PatchStep("finish", None, "finished"),
        },
    )
    runtime = LangGraphComparisonRuntime(workflow, now_factory=AdvancingClock())
    initial = runtime.create(thread_id="thread-1", run_id="run-1")

    result = await runtime.run(initial)

    assert result.state.status is AgentRunStatus.SUCCEEDED
    assert result.state.step_index == 2
    assert result.state.checkpoint_version == 2
    assert result.state.state_data == {"loaded": True, "finished": True}
    assert result.completed_steps == ("load", "finish")
    versions = {snapshot.state.checkpoint_version for snapshot in await runtime.history(initial)}
    assert versions == {0, 1, 2}


@pytest.mark.asyncio
async def test_langgraph_comparator_resumes_failed_node_from_last_checkpoint() -> None:
    """节点崩溃后使用相同 Run 游标恢复时不得推进失败前 checkpoint。"""

    step = CrashOnceStep()
    workflow = AgentWorkflow(
        name="recoverable",
        version="1",
        start_step=step.name,
        steps={step.name: step},
    )
    runtime = LangGraphComparisonRuntime(workflow, now_factory=AdvancingClock())
    initial = runtime.create(thread_id="thread-1", run_id="run-1")

    with pytest.raises(WorkerCrash, match="Worker 中断"):
        await runtime.run(initial)

    failed_history = await runtime.history(initial)
    assert {snapshot.state.checkpoint_version for snapshot in failed_history} == {0}

    recovered = await runtime.run(initial, resume=True)

    assert recovered.state.status is AgentRunStatus.SUCCEEDED
    assert recovered.state.checkpoint_version == 1
    assert recovered.state.output_data == {"recovered": True}
    assert recovered.completed_steps == (step.name,)
    assert step.calls == 2


@pytest.mark.asyncio
async def test_langgraph_comparator_stops_before_exhausted_step_budget() -> None:
    """步骤预算耗尽后 LangGraph 对照节点不得调用下一业务步骤。"""

    first = CountingStep("first", "second")
    second = CountingStep("second", None)
    workflow = AgentWorkflow(
        name="step-budget",
        version="1",
        start_step=first.name,
        steps={first.name: first, second.name: second},
    )
    runtime = LangGraphComparisonRuntime(workflow, now_factory=AdvancingClock())
    initial = runtime.create(
        thread_id="thread-1",
        run_id="run-1",
        budget=AgentBudget(max_steps=1),
    )

    result = await runtime.run(initial)

    assert result.state.status is AgentRunStatus.BUDGET_EXCEEDED
    assert result.state.last_error == "max_steps"
    assert result.state.checkpoint_version == 2
    assert result.state.state_data == {"first": True}
    assert result.completed_steps == ("first",)
    assert first.calls == 1
    assert second.calls == 0
