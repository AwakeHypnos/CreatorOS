"""研究、创作、审核子 Agent 使用的受控任务委托领域契约。"""

from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum

from creatoros.domain.agent_runtime import AgentBudget, AgentUsage, JsonValue
from creatoros.domain.models import utc_now


class DelegatedAgentRole(StrEnum):
    """限定当前业务允许委托的三类子 Agent。"""

    RESEARCHER = "researcher"
    CREATOR = "creator"
    REVIEWER = "reviewer"


class DelegationStatus(StrEnum):
    """定义委托任务从请求到终止的确定性状态。"""

    REQUESTED = "requested"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"
    TIMED_OUT = "timed_out"
    BUDGET_EXCEEDED = "budget_exceeded"


class DelegationInputKind(StrEnum):
    """标识子 Agent 可按引用解析的输入类别。"""

    USER_BRIEF = "user_brief"
    CONTEXT_ITEM = "context_item"
    EVIDENCE = "evidence"
    ARTIFACT = "artifact"
    STRATEGY_MEMORY = "strategy_memory"
    DELEGATION_RESULT = "delegation_result"


@dataclass(frozen=True, slots=True)
class DelegationContextRef:
    """只传递可授权解析的引用，不携带父线程完整上下文正文。"""

    id: str
    kind: DelegationInputKind
    source_id: str
    token_count: int
    injection_reason: str

    def __post_init__(self) -> None:
        """拒绝无法解析、无注入理由或无 Token 坐标的引用。"""

        for name, value in (
            ("id", self.id),
            ("source_id", self.source_id),
            ("injection_reason", self.injection_reason),
        ):
            if not value.strip():
                raise ValueError(f"{name} 不能为空")
        if self.token_count <= 0:
            raise ValueError("token_count 必须大于 0")


@dataclass(frozen=True, slots=True)
class DelegationTask:
    """描述父 Agent 向单个受控子 Agent 发出的最小任务信封。"""

    id: str
    workspace_id: str
    parent_run_id: str
    parent_step_id: str
    role: DelegatedAgentRole
    objective: str
    input_refs: tuple[DelegationContextRef, ...]
    output_schema: str
    allowed_tools: tuple[str, ...]
    budget: AgentBudget
    status: DelegationStatus = DelegationStatus.REQUESTED
    attempt: int = 1
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    deadline_at: datetime | None = None
    last_error: str | None = None

    def __post_init__(self) -> None:
        """校验父子关联、引用去重、工具白名单和独立预算。"""

        for name, value in (
            ("id", self.id),
            ("workspace_id", self.workspace_id),
            ("parent_run_id", self.parent_run_id),
            ("parent_step_id", self.parent_step_id),
            ("objective", self.objective),
            ("output_schema", self.output_schema),
        ):
            if not value.strip():
                raise ValueError(f"{name} 不能为空")
        if not self.input_refs:
            raise ValueError("input_refs 不能为空")
        ref_ids = [item.id for item in self.input_refs]
        if len(set(ref_ids)) != len(ref_ids):
            raise ValueError("input_refs 不能包含重复 ID")
        if not self.allowed_tools or any(not item.strip() for item in self.allowed_tools):
            raise ValueError("allowed_tools 必须包含非空工具名")
        if len(set(self.allowed_tools)) != len(self.allowed_tools):
            raise ValueError("allowed_tools 不能重复")
        if self.attempt <= 0:
            raise ValueError("attempt 必须大于 0")
        _require_timezone("created_at", self.created_at)
        _require_timezone("updated_at", self.updated_at)
        if self.updated_at < self.created_at:
            raise ValueError("updated_at 不能早于 created_at")
        if self.deadline_at is not None:
            _require_timezone("deadline_at", self.deadline_at)
            if self.deadline_at <= self.created_at:
                raise ValueError("deadline_at 必须晚于 created_at")
        if self.status is DelegationStatus.FAILED and not self.last_error:
            raise ValueError("失败任务必须记录 last_error")
        if self.status is not DelegationStatus.FAILED and self.last_error is not None:
            raise ValueError("只有失败任务允许记录 last_error")

    @property
    def context_tokens(self) -> int:
        """返回父 Agent 显式委托的上下文 Token 总量。"""

        return sum(item.token_count for item in self.input_refs)

    def transition(
        self,
        target: DelegationStatus,
        *,
        at: datetime,
        last_error: str | None = None,
    ) -> "DelegationTask":
        """按受控状态图推进任务并更新时间。"""

        _require_timezone("at", at)
        allowed = {
            DelegationStatus.REQUESTED: {
                DelegationStatus.RUNNING,
                DelegationStatus.CANCELED,
            },
            DelegationStatus.RUNNING: {
                DelegationStatus.SUCCEEDED,
                DelegationStatus.FAILED,
                DelegationStatus.CANCELED,
                DelegationStatus.TIMED_OUT,
                DelegationStatus.BUDGET_EXCEEDED,
            },
        }
        if target not in allowed.get(self.status, set()):
            raise ValueError(f"不允许从 {self.status.value} 转换到 {target.value}")
        error = last_error if target is DelegationStatus.FAILED else None
        if target is DelegationStatus.FAILED and not error:
            raise ValueError("失败转换必须提供 last_error")
        return replace(
            self,
            status=target,
            updated_at=at,
            last_error=error,
        )


@dataclass(frozen=True, slots=True)
class DelegationPolicy:
    """定义单一角色可读取的引用、可调用工具和预算上限。"""

    role: DelegatedAgentRole
    allowed_input_kinds: frozenset[DelegationInputKind]
    allowed_tools: frozenset[str]
    max_input_refs: int
    max_context_tokens: int
    max_budget: AgentBudget

    def __post_init__(self) -> None:
        """拒绝空白名单或无效上下文上限。"""

        if not self.allowed_input_kinds:
            raise ValueError("allowed_input_kinds 不能为空")
        if not self.allowed_tools or any(not item.strip() for item in self.allowed_tools):
            raise ValueError("allowed_tools 不能为空")
        if self.max_input_refs <= 0 or self.max_context_tokens <= 0:
            raise ValueError("委托上下文上限必须大于 0")

    def validate(self, task: DelegationTask) -> None:
        """验证角色、引用、工具和所有预算维度均不越权。"""

        if task.role is not self.role:
            raise ValueError("委托角色与策略不一致")
        if len(task.input_refs) > self.max_input_refs:
            raise ValueError("委托引用数量超过策略上限")
        if task.context_tokens > self.max_context_tokens:
            raise ValueError("委托上下文 Token 超过策略上限")
        if not {item.kind for item in task.input_refs} <= self.allowed_input_kinds:
            raise ValueError("委托包含角色无权读取的引用类别")
        if not set(task.allowed_tools) <= self.allowed_tools:
            raise ValueError("委托包含角色无权调用的工具")
        _validate_budget(task.budget, self.max_budget)


@dataclass(frozen=True, slots=True)
class DelegationResult:
    """保存子 Agent 返回父 Agent 的结构化结果引用和实际用量。"""

    task_id: str
    output_schema: str
    artifact_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    summary: str
    usage: AgentUsage
    completed_at: datetime
    output_data: dict[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """要求结果可关联、可追溯且至少包含一个输出引用。"""

        for name, value in (
            ("task_id", self.task_id),
            ("output_schema", self.output_schema),
            ("summary", self.summary),
        ):
            if not value.strip():
                raise ValueError(f"{name} 不能为空")
        if not self.artifact_ids and not self.evidence_ids:
            raise ValueError("委托结果必须包含 Artifact 或 Evidence 引用")
        for name, values in (
            ("artifact_ids", self.artifact_ids),
            ("evidence_ids", self.evidence_ids),
        ):
            if len(set(values)) != len(values):
                raise ValueError(f"{name} 不能重复")
        _require_timezone("completed_at", self.completed_at)


def _validate_budget(actual: AgentBudget, maximum: AgentBudget) -> None:
    """逐维验证子 Agent 预算不超过角色策略。"""

    for name in (
        "max_steps",
        "max_tool_calls",
        "max_input_tokens",
        "max_output_tokens",
        "max_elapsed_seconds",
        "max_cost_usd",
    ):
        if getattr(actual, name) > getattr(maximum, name):
            raise ValueError(f"委托预算 {name} 超过角色策略")


def _require_timezone(name: str, value: datetime) -> None:
    """要求委托协议时间包含时区。"""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须包含时区")
