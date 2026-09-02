"""受控子 Agent 的引用解析、执行和结果汇聚应用服务。"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from creatoros.domain.agent_delegation import (
    DelegatedAgentRole,
    DelegationContextRef,
    DelegationInputKind,
    DelegationPolicy,
    DelegationResult,
    DelegationStatus,
    DelegationTask,
)
from creatoros.domain.agent_runtime import AgentBudget, JsonValue
from creatoros.domain.models import utc_now


class DelegationBudgetExceededError(RuntimeError):
    """表示子 Agent 实际用量超过独立委托预算。"""


@dataclass(frozen=True, slots=True)
class ResolvedDelegationInput:
    """保存子 Agent 按授权引用解析出的单项输入。"""

    ref_id: str
    kind: DelegationInputKind
    payload: dict[str, JsonValue]

    def __post_init__(self) -> None:
        """要求解析结果仍可关联到原委托引用。"""

        if not self.ref_id.strip():
            raise ValueError("ref_id 不能为空")
        if not self.payload:
            raise ValueError("payload 不能为空")


class DelegationContextResolver(Protocol):
    """声明子 Agent 只能通过单条授权引用读取上下文。"""

    def resolve(
        self,
        workspace_id: str,
        context_ref: DelegationContextRef,
    ) -> ResolvedDelegationInput:
        """解析一条引用，不接收父线程 state_data。"""

        ...


class DelegatedAgentExecutor(Protocol):
    """声明单一角色子 Agent 的执行接口。"""

    role: DelegatedAgentRole

    async def execute(
        self,
        task: DelegationTask,
        inputs: Sequence[ResolvedDelegationInput],
    ) -> DelegationResult:
        """在任务工具和预算边界内返回结构化引用结果。"""

        ...


class DelegationStore(Protocol):
    """声明委托任务和结果的可重放持久化接口。"""

    def create(self, task: DelegationTask) -> DelegationTask:
        """幂等创建任务并返回数据库当前状态。"""

        ...

    def save_task(self, task: DelegationTask) -> None:
        """保存运行中或终止状态。"""

        ...

    def complete(self, task: DelegationTask, result: DelegationResult) -> None:
        """原子保存成功任务和结构化结果。"""

        ...

    def load_result(self, task_id: str) -> DelegationResult | None:
        """读取已完成任务结果供幂等重放。"""

        ...


class TaskDelegationService:
    """执行角色策略校验、引用解析、独立预算和终态持久化。"""

    def __init__(
        self,
        store: DelegationStore,
        resolver: DelegationContextResolver,
        executors: Mapping[DelegatedAgentRole, DelegatedAgentExecutor],
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        """注入委托存储、引用解析器和角色执行器。"""

        if set(executors) != set(DelegatedAgentRole):
            raise ValueError("必须为研究、创作、审核角色分别配置执行器")
        if any(role is not executor.role for role, executor in executors.items()):
            raise ValueError("执行器角色与注册键不一致")
        self.store = store
        self.resolver = resolver
        self.executors = executors
        self.now = now

    async def execute(
        self,
        task: DelegationTask,
        policy: DelegationPolicy,
    ) -> DelegationResult:
        """幂等执行一项委托，并将所有终态写入独立任务记录。"""

        policy.validate(task)
        current = self.store.create(task)
        if current.status is DelegationStatus.SUCCEEDED:
            result = self.store.load_result(current.id)
            if result is None:
                raise RuntimeError("成功委托缺少持久化结果")
            return result
        if current.status not in {
            DelegationStatus.REQUESTED,
            DelegationStatus.RUNNING,
        }:
            raise ValueError(f"委托任务已经终止：{current.status.value}")
        running = current
        if current.status is DelegationStatus.REQUESTED:
            running = current.transition(DelegationStatus.RUNNING, at=self.now())
            self.store.save_task(running)
        try:
            inputs = self._resolve_inputs(running)
            result = await self.executors[running.role].execute(running, inputs)
            self._validate_result(running, result)
            succeeded = running.transition(
                DelegationStatus.SUCCEEDED,
                at=result.completed_at,
            )
            self.store.complete(succeeded, result)
            return result
        except DelegationBudgetExceededError:
            exceeded = running.transition(
                DelegationStatus.BUDGET_EXCEEDED,
                at=self.now(),
            )
            self.store.save_task(exceeded)
            raise
        except TimeoutError:
            timed_out = running.transition(
                DelegationStatus.TIMED_OUT,
                at=self.now(),
            )
            self.store.save_task(timed_out)
            raise
        except Exception as error:
            failed = running.transition(
                DelegationStatus.FAILED,
                at=self.now(),
                last_error=type(error).__name__,
            )
            self.store.save_task(failed)
            raise

    def _resolve_inputs(
        self,
        task: DelegationTask,
    ) -> tuple[ResolvedDelegationInput, ...]:
        """按信封顺序逐条解析引用并拒绝解析器替换 ID 或类别。"""

        resolved: list[ResolvedDelegationInput] = []
        for context_ref in task.input_refs:
            item = self.resolver.resolve(task.workspace_id, context_ref)
            if item.ref_id != context_ref.id or item.kind is not context_ref.kind:
                raise ValueError("上下文解析结果与委托引用不一致")
            resolved.append(item)
        return tuple(resolved)

    @staticmethod
    def _validate_result(task: DelegationTask, result: DelegationResult) -> None:
        """校验结果关联、Schema、Deadline 和所有实际预算维度。"""

        if result.task_id != task.id:
            raise ValueError("委托结果 task_id 不一致")
        if result.output_schema != task.output_schema:
            raise ValueError("委托结果 output_schema 不一致")
        if task.deadline_at is not None and result.completed_at > task.deadline_at:
            raise TimeoutError("子 Agent 超过委托截止时间")
        violation = _usage_budget_violation(result, task.budget)
        if violation is not None:
            raise DelegationBudgetExceededError(violation)


def _usage_budget_violation(
    result: DelegationResult,
    budget: AgentBudget,
) -> str | None:
    """返回子 Agent 实际用量首次违反的预算维度。"""

    checks = (
        ("steps", result.usage.steps, budget.max_steps),
        ("tool_calls", result.usage.tool_calls, budget.max_tool_calls),
        ("input_tokens", result.usage.input_tokens, budget.max_input_tokens),
        ("output_tokens", result.usage.output_tokens, budget.max_output_tokens),
        ("elapsed_ms", result.usage.elapsed_ms, budget.max_elapsed_seconds * 1_000),
        ("cost_usd", result.usage.cost_usd, budget.max_cost_usd),
    )
    for name, actual, maximum in checks:
        if actual > maximum:
            return f"{name} 超过委托预算：{actual} > {maximum}"
    return None
