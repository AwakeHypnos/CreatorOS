"""基于 LangGraph 的独立 Runtime 对照适配器。"""

import asyncio
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, TypedDict, cast
from uuid import uuid4

from langchain_core.runnables import RunnableConfig, RunnableLambda
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from creatoros.application.agent_runtime import AgentWorkflow, StepResult
from creatoros.domain.agent_runtime import (
    AgentBudget,
    AgentRunStatus,
    AgentState,
    AgentUsage,
    Artifact,
    JsonValue,
    ToolCall,
)
from creatoros.domain.models import utc_now


@dataclass(frozen=True, slots=True)
class LangGraphComparisonResult:
    """暴露框架无关状态和步骤事实，隐藏 LangGraph 私有 checkpoint。"""

    state: AgentState
    completed_steps: tuple[str, ...] = ()
    tool_calls: tuple[ToolCall, ...] = ()
    artifacts: tuple[Artifact, ...] = ()


class _LangGraphState(TypedDict):
    """限制只进入 LangGraph checkpoint 的内部状态字段。"""

    agent_state: AgentState
    completed_steps: tuple[str, ...]
    tool_calls: tuple[ToolCall, ...]
    artifacts: tuple[Artifact, ...]


class LangGraphComparisonRuntime:
    """使用相同工作流步骤执行对照实验，不替代产品自研 Runtime。"""

    terminal_statuses = {
        AgentRunStatus.SUCCEEDED,
        AgentRunStatus.FAILED,
        AgentRunStatus.CANCELED,
        AgentRunStatus.TIMED_OUT,
        AgentRunStatus.BUDGET_EXCEEDED,
    }
    end_route = "__creatoros_end__"

    def __init__(
        self,
        workflow: AgentWorkflow,
        *,
        checkpointer: BaseCheckpointSaver[str] | None = None,
        now_factory: Callable[[], datetime] = utc_now,
        id_factory: Callable[[], str] = lambda: str(uuid4()),
        monotonic_factory: Callable[[], float] | None = None,
    ) -> None:
        """注入领域工作流、对照 checkpoint 和确定性测试依赖。"""

        self.workflow = workflow
        self.checkpointer = checkpointer or InMemorySaver()
        self._now_factory = now_factory
        self._id_factory = id_factory
        self._monotonic_factory = monotonic_factory
        builder = StateGraph(_LangGraphState)
        route_map: dict[Hashable, str] = {step_name: step_name for step_name in workflow.steps}
        route_map[self.end_route] = END
        for step_name in workflow.steps:
            builder.add_node(step_name, RunnableLambda(self._node(step_name)))
            builder.add_conditional_edges(step_name, self._route, route_map)
        builder.add_edge(START, workflow.start_step)
        self.graph = builder.compile(
            checkpointer=self.checkpointer,
            name=f"creatoros-comparison-{workflow.name}-{workflow.version}",
        )

    def create(
        self,
        *,
        thread_id: str,
        input_data: dict[str, JsonValue] | None = None,
        budget: AgentBudget | None = None,
        run_id: str | None = None,
    ) -> LangGraphComparisonResult:
        """创建与自研 Runtime 相同的版本 0 领域状态。"""

        now = self._now()
        return LangGraphComparisonResult(
            state=AgentState(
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
        )

    async def run(
        self,
        result: LangGraphComparisonResult,
        *,
        resume: bool = False,
    ) -> LangGraphComparisonResult:
        """启动新图执行，或使用同一 Run 游标从失败节点恢复。"""

        self._validate_workflow(result.state)
        if result.state.status in self.terminal_statuses:
            return result
        graph_input = None if resume else self._to_graph_state(result)
        output = await self.graph.ainvoke(graph_input, config=self._config(result.state))
        graph_state = cast(_LangGraphState, output)
        return self._from_graph_state(graph_state)

    async def history(
        self,
        result: LangGraphComparisonResult,
    ) -> tuple[LangGraphComparisonResult, ...]:
        """按新到旧返回包含 CreatorOS 领域状态的 LangGraph checkpoint。"""

        snapshots: list[LangGraphComparisonResult] = []
        async for snapshot in self.graph.aget_state_history(self._config(result.state)):
            values = cast(_LangGraphState, snapshot.values)
            if "agent_state" in values:
                snapshots.append(self._from_graph_state(values))
        return tuple(snapshots)

    def _node(
        self,
        step_name: str,
    ) -> Callable[[_LangGraphState], Awaitable[dict[str, Any]]]:
        """为每个领域步骤创建隔离的异步 LangGraph 节点。"""

        async def run_node(graph_state: _LangGraphState) -> dict[str, Any]:
            """在节点内执行确定性控制并产出单个领域 checkpoint。"""

            return dict(await self._run_step(step_name, graph_state))

        return run_node

    async def _run_step(
        self,
        step_name: str,
        graph_state: _LangGraphState,
    ) -> _LangGraphState:
        """执行一步并对齐自研 Runtime 的恢复、重试和预算语义。"""

        state = graph_state["agent_state"]
        if state.cancel_requested_at is not None:
            return self._terminal_checkpoint(
                graph_state,
                AgentRunStatus.CANCELED,
                "cancel_requested",
            )
        violation = self._budget_violation(state.usage, state.budget, before_step=True)
        if violation is not None:
            return self._terminal_checkpoint(
                graph_state,
                AgentRunStatus.BUDGET_EXCEEDED,
                violation,
            )
        if state.next_step != step_name:
            raise ValueError(f"LangGraph 路由与领域 next_step 不一致：{step_name}")
        step = self.workflow.steps[step_name]
        policy = self.workflow.policy_for(step_name)
        failed_usage = AgentUsage()
        for attempt in range(1, policy.max_attempts + 1):
            started_at = self._monotonic()
            try:
                async with asyncio.timeout(policy.timeout_seconds):
                    step_result = await step.run(state)
                self._validate_result(step_result)
            except Exception as exc:
                failed_usage = self._add_usage(
                    failed_usage,
                    AgentUsage(elapsed_ms=self._elapsed_ms(started_at)),
                )
                if attempt < policy.max_attempts:
                    continue
                status = (
                    AgentRunStatus.TIMED_OUT
                    if isinstance(exc, TimeoutError)
                    else AgentRunStatus.FAILED
                )
                return self._terminal_checkpoint(
                    graph_state,
                    status,
                    type(exc).__name__,
                    usage=self._add_usage(state.usage, failed_usage),
                )
            result_usage = self._add_usage(
                step_result.usage,
                AgentUsage(elapsed_ms=self._elapsed_ms(started_at)),
            )
            return self._step_checkpoint(
                graph_state,
                step_name,
                step_result,
                self._add_usage(failed_usage, result_usage),
            )
        raise AssertionError("步骤尝试循环必须返回结果")

    def _step_checkpoint(
        self,
        graph_state: _LangGraphState,
        step_name: str,
        result: StepResult,
        usage_delta: AgentUsage,
    ) -> _LangGraphState:
        """合并步骤结果并推进一次 CreatorOS 领域 checkpoint。"""

        state = graph_state["agent_state"]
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
        succeeded = result.next_step is None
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
            updated_at=self._now(),
        )
        return {
            "agent_state": next_state,
            "completed_steps": (*graph_state["completed_steps"], step_name),
            "tool_calls": (*graph_state["tool_calls"], *result.tool_calls),
            "artifacts": (*graph_state["artifacts"], *result.artifacts),
        }

    def _terminal_checkpoint(
        self,
        graph_state: _LangGraphState,
        status: AgentRunStatus,
        reason: str,
        *,
        usage: AgentUsage | None = None,
    ) -> _LangGraphState:
        """在节点边界保存取消、失败、超时或预算终态。"""

        state = graph_state["agent_state"]
        return {
            **graph_state,
            "agent_state": replace(
                state,
                status=status,
                next_step=None,
                checkpoint_version=state.checkpoint_version + 1,
                usage=usage or state.usage,
                last_error=reason,
                updated_at=self._now(),
            ),
        }

    def _route(self, graph_state: _LangGraphState) -> str:
        """只根据 CreatorOS 领域 next_step 选择下一节点。"""

        return graph_state["agent_state"].next_step or self.end_route

    def _validate_workflow(self, state: AgentState) -> None:
        """禁止用其他工作流版本恢复同一对照 Run。"""

        if (
            state.workflow_name != self.workflow.name
            or state.workflow_version != self.workflow.version
        ):
            raise ValueError("Agent Run 与 LangGraph 对照工作流不匹配")

    def _validate_result(self, result: StepResult) -> None:
        """拒绝步骤跳转到没有注册的节点。"""

        if result.next_step is not None and result.next_step not in self.workflow.steps:
            raise ValueError(f"步骤返回未注册的 next_step：{result.next_step}")

    def _config(self, state: AgentState) -> RunnableConfig:
        """使用线程和 Run 组合键隔离 LangGraph 私有 checkpoint。"""

        return {
            "configurable": {
                "thread_id": f"{state.thread_id}:{state.run_id}",
            }
        }

    @staticmethod
    def _to_graph_state(result: LangGraphComparisonResult) -> _LangGraphState:
        """把对照结果投影为 LangGraph 内部状态。"""

        return {
            "agent_state": result.state,
            "completed_steps": result.completed_steps,
            "tool_calls": result.tool_calls,
            "artifacts": result.artifacts,
        }

    @staticmethod
    def _from_graph_state(graph_state: _LangGraphState) -> LangGraphComparisonResult:
        """从私有图状态还原框架无关对照结果。"""

        return LangGraphComparisonResult(
            state=graph_state["agent_state"],
            completed_steps=graph_state["completed_steps"],
            tool_calls=graph_state["tool_calls"],
            artifacts=graph_state["artifacts"],
        )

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
        """按自研 Runtime 相同顺序判断首个预算违规项。"""

        checks = (
            (
                usage.steps >= budget.max_steps if before_step else usage.steps > budget.max_steps,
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
        """读取单调时钟以计算节点执行耗时。"""

        if self._monotonic_factory is not None:
            return self._monotonic_factory()
        return asyncio.get_running_loop().time()

    def _elapsed_ms(self, started_at: float) -> int:
        """把单调时钟差转换为非负毫秒。"""

        return max(0, round((self._monotonic() - started_at) * 1000))

    def _now(self) -> datetime:
        """读取并校验对照状态使用的带时区时间。"""

        value = self._now_factory()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("LangGraph 对照时钟必须返回带时区 datetime")
        return value
