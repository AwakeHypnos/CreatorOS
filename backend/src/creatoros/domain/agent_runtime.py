"""与编排框架无关的 Agent Runtime 领域契约。"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from creatoros.domain.models import utc_now

type JsonValue = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]


class AgentRunStatus(StrEnum):
    """Agent Run 的确定性生命周期状态。"""

    CREATED = "created"
    RUNNING = "running"
    WAITING = "waiting"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"
    TIMED_OUT = "timed_out"
    BUDGET_EXCEEDED = "budget_exceeded"


class AgentEventType(StrEnum):
    """可追加写入 Trace 的 Agent 事件类型。"""

    RUN_CREATED = "run_created"
    RUN_STARTED = "run_started"
    STEP_STARTED = "step_started"
    STEP_COMPLETED = "step_completed"
    STEP_FAILED = "step_failed"
    TOOL_CALL_REQUESTED = "tool_call_requested"
    TOOL_CALL_COMPLETED = "tool_call_completed"
    ARTIFACT_CREATED = "artifact_created"
    CHECKPOINT_SAVED = "checkpoint_saved"
    RETRY_SCHEDULED = "retry_scheduled"
    RUN_WAITING = "run_waiting"
    RUN_SUCCEEDED = "run_succeeded"
    RUN_FAILED = "run_failed"
    RUN_CANCELED = "run_canceled"
    RUN_TIMED_OUT = "run_timed_out"
    BUDGET_EXCEEDED = "budget_exceeded"


class ToolCallStatus(StrEnum):
    """单次 Tool 调用的执行状态。"""

    REQUESTED = "requested"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"
    TIMED_OUT = "timed_out"


class ArtifactKind(StrEnum):
    """Runtime 可追踪的通用产物类别。"""

    TEXT = "text"
    JSON = "json"
    FILE = "file"


@dataclass(frozen=True, slots=True)
class AgentBudget:
    """限制单个 Run 可消耗的步骤、Tool、Token、时间和费用。"""

    max_steps: int = 32
    max_tool_calls: int = 64
    max_input_tokens: int = 100_000
    max_output_tokens: int = 20_000
    max_elapsed_seconds: float = 900.0
    max_cost_usd: float = 10.0

    def __post_init__(self) -> None:
        """拒绝无法形成有效上限的预算配置。"""

        for name, value in (
            ("max_steps", self.max_steps),
            ("max_tool_calls", self.max_tool_calls),
            ("max_input_tokens", self.max_input_tokens),
            ("max_output_tokens", self.max_output_tokens),
            ("max_elapsed_seconds", self.max_elapsed_seconds),
            ("max_cost_usd", self.max_cost_usd),
        ):
            if value <= 0:
                raise ValueError(f"{name} 必须大于 0")


@dataclass(frozen=True, slots=True)
class AgentUsage:
    """记录 Run 已消耗的确定性预算计数。"""

    steps: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    elapsed_ms: int = 0
    cost_usd: float = 0.0

    def __post_init__(self) -> None:
        """防止负计数破坏预算判定。"""

        for name, value in (
            ("steps", self.steps),
            ("tool_calls", self.tool_calls),
            ("input_tokens", self.input_tokens),
            ("output_tokens", self.output_tokens),
            ("elapsed_ms", self.elapsed_ms),
            ("cost_usd", self.cost_usd),
        ):
            if value < 0:
                raise ValueError(f"{name} 不能小于 0")


@dataclass(frozen=True, slots=True)
class AgentState:
    """可完整写入 checkpoint 的 Agent Run 状态快照。"""

    run_id: str
    thread_id: str
    workflow_name: str
    workflow_version: str
    status: AgentRunStatus = AgentRunStatus.CREATED
    next_step: str | None = None
    step_index: int = 0
    checkpoint_version: int = 0
    input_data: dict[str, JsonValue] = field(default_factory=dict)
    state_data: dict[str, JsonValue] = field(default_factory=dict)
    output_data: dict[str, JsonValue] = field(default_factory=dict)
    budget: AgentBudget = field(default_factory=AgentBudget)
    usage: AgentUsage = field(default_factory=AgentUsage)
    cancel_requested_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        """校验恢复定位字段和 checkpoint 版本。"""

        _require_identifiers(
            run_id=self.run_id,
            thread_id=self.thread_id,
            workflow_name=self.workflow_name,
            workflow_version=self.workflow_version,
        )
        if self.step_index < 0:
            raise ValueError("step_index 不能小于 0")
        if self.checkpoint_version < 0:
            raise ValueError("checkpoint_version 不能小于 0")
        _require_timezone("created_at", self.created_at)
        _require_timezone("updated_at", self.updated_at)
        if self.cancel_requested_at is not None:
            _require_timezone("cancel_requested_at", self.cancel_requested_at)


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """按 Run 内序号追加写入的不可变 Trace 事实。"""

    id: str
    run_id: str
    sequence: int
    event_type: AgentEventType
    occurred_at: datetime = field(default_factory=utc_now)
    step_id: str | None = None
    tool_call_id: str | None = None
    artifact_id: str | None = None
    payload: dict[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """保证事件可排序且关联标识有效。"""

        _require_identifiers(id=self.id, run_id=self.run_id)
        if self.sequence <= 0:
            raise ValueError("sequence 必须大于 0")
        _require_timezone("occurred_at", self.occurred_at)


@dataclass(frozen=True, slots=True)
class ToolCall:
    """记录一次受控且可幂等重试的 Tool 调用。"""

    id: str
    run_id: str
    step_id: str
    tool_name: str
    idempotency_key: str
    arguments: dict[str, JsonValue] = field(default_factory=dict)
    status: ToolCallStatus = ToolCallStatus.REQUESTED
    attempt: int = 1
    timeout_seconds: float = 30.0
    result: dict[str, JsonValue] | None = None
    error_code: str | None = None
    error_message: str | None = None
    requested_at: datetime = field(default_factory=utc_now)
    started_at: datetime | None = None
    completed_at: datetime | None = None

    def __post_init__(self) -> None:
        """校验 Tool 的恢复、重试和超时坐标。"""

        _require_identifiers(
            id=self.id,
            run_id=self.run_id,
            step_id=self.step_id,
            tool_name=self.tool_name,
            idempotency_key=self.idempotency_key,
        )
        if self.attempt <= 0:
            raise ValueError("attempt 必须大于 0")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds 必须大于 0")
        _require_timezone("requested_at", self.requested_at)
        if self.started_at is not None:
            _require_timezone("started_at", self.started_at)
        if self.completed_at is not None:
            _require_timezone("completed_at", self.completed_at)


@dataclass(frozen=True, slots=True)
class Artifact:
    """引用步骤生成的可追踪产物，不在领域对象中保存大文件正文。"""

    id: str
    run_id: str
    step_id: str
    kind: ArtifactKind
    name: str
    locator: str
    media_type: str
    size_bytes: int = 0
    sha256: str | None = None
    metadata: dict[str, JsonValue] = field(default_factory=dict)
    created_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        """保证产物引用可审计且大小有效。"""

        _require_identifiers(
            id=self.id,
            run_id=self.run_id,
            step_id=self.step_id,
            name=self.name,
            locator=self.locator,
            media_type=self.media_type,
        )
        if self.size_bytes < 0:
            raise ValueError("size_bytes 不能小于 0")
        _require_timezone("created_at", self.created_at)


def _require_identifiers(**values: str) -> None:
    """统一拒绝空白领域标识，避免生成不可关联的 Trace。"""

    for name, value in values.items():
        if not value.strip():
            raise ValueError(f"{name} 不能为空")


def _require_timezone(name: str, value: datetime) -> None:
    """要求 checkpoint 和事件时间使用带时区的时间戳。"""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须包含时区")
