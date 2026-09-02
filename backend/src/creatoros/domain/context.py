"""与检索实现和模型 SDK 无关的上下文领域契约。"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import IntEnum, StrEnum

from creatoros.domain.agent_runtime import JsonValue
from creatoros.domain.models import utc_now


class ContextSourceKind(StrEnum):
    """标识上下文事实来自哪类受控业务来源。"""

    USER_PROFILE = "user_profile"
    EVIDENCE = "evidence"
    CONTENT = "content"
    METRIC = "metric"
    PLATFORM_RULE = "platform_rule"
    CAPABILITY = "capability"
    THREAD = "thread"
    STRATEGY_MEMORY = "strategy_memory"


class ContextPriority(IntEnum):
    """定义上下文裁剪时使用的稳定优先级。"""

    LOW = 25
    NORMAL = 50
    HIGH = 75
    REQUIRED = 100


class ContextInjectionReason(StrEnum):
    """记录一条上下文为何被注入当前模型调用。"""

    REQUIRED = "required"
    USER_SELECTED = "user_selected"
    RECENT_THREAD = "recent_thread"
    KEYWORD_RETRIEVAL = "keyword_retrieval"
    SEMANTIC_RETRIEVAL = "semantic_retrieval"
    HYBRID_RETRIEVAL = "hybrid_retrieval"
    JIT_RETRIEVAL = "jit_retrieval"
    COMPACTION_SUMMARY = "compaction_summary"


@dataclass(frozen=True, slots=True)
class ContextSource:
    """保存上下文来源、版本和观测时间，支持证据追溯。"""

    kind: ContextSourceKind
    source_id: str
    observed_at: datetime
    locator: str | None = None
    version: str | None = None

    def __post_init__(self) -> None:
        """拒绝无法追溯或无法比较新鲜度的来源。"""

        if not self.source_id.strip():
            raise ValueError("source_id 不能为空")
        _require_timezone("observed_at", self.observed_at)
        if self.locator is not None and not self.locator.strip():
            raise ValueError("locator 不能是空白字符串")
        if self.version is not None and not self.version.strip():
            raise ValueError("version 不能是空白字符串")


@dataclass(frozen=True, slots=True)
class ContextItem:
    """描述一次模型调用可选择的最小上下文单元。"""

    id: str
    workspace_id: str
    content: str
    token_count: int
    source: ContextSource
    priority: ContextPriority
    ttl_seconds: int | None
    injection_reason: ContextInjectionReason
    retrieved_at: datetime = field(default_factory=utc_now)
    metadata: dict[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """校验租户边界、Token 计数、TTL 和时间坐标。"""

        for name, value in (
            ("id", self.id),
            ("workspace_id", self.workspace_id),
            ("content", self.content),
        ):
            if not value.strip():
                raise ValueError(f"{name} 不能为空")
        if self.token_count <= 0:
            raise ValueError("token_count 必须大于 0")
        if self.ttl_seconds is not None and self.ttl_seconds <= 0:
            raise ValueError("ttl_seconds 必须大于 0")
        _require_timezone("retrieved_at", self.retrieved_at)

    @property
    def expires_at(self) -> datetime | None:
        """根据检索时刻和 TTL 计算过期边界。"""

        if self.ttl_seconds is None:
            return None
        return self.retrieved_at + timedelta(seconds=self.ttl_seconds)

    def is_expired(self, at: datetime) -> bool:
        """判断上下文在指定带时区时刻是否已经过期。"""

        _require_timezone("at", at)
        expires_at = self.expires_at
        return expires_at is not None and at >= expires_at


@dataclass(frozen=True, slots=True)
class ContextPolicy:
    """约束单次模型调用可注入的上下文数量、Token 和新鲜度。"""

    max_total_tokens: int = 24_000
    max_items: int = 64
    max_item_tokens: int = 4_000
    minimum_priority: ContextPriority = ContextPriority.LOW
    allow_expired: bool = False
    compaction_trigger_ratio: float = 0.8

    def __post_init__(self) -> None:
        """拒绝无效预算和无法触发的压缩比例。"""

        for name, value in (
            ("max_total_tokens", self.max_total_tokens),
            ("max_items", self.max_items),
            ("max_item_tokens", self.max_item_tokens),
        ):
            if value <= 0:
                raise ValueError(f"{name} 必须大于 0")
        if self.max_item_tokens > self.max_total_tokens:
            raise ValueError("max_item_tokens 不能超过 max_total_tokens")
        if not 0 < self.compaction_trigger_ratio <= 1:
            raise ValueError("compaction_trigger_ratio 必须位于 (0, 1]")

    def accepts(self, item: ContextItem, *, at: datetime) -> bool:
        """按优先级、单项 Token 和 TTL 判断候选是否可进入选择阶段。"""

        _require_timezone("at", at)
        return (
            item.priority >= self.minimum_priority
            and item.token_count <= self.max_item_tokens
            and (self.allow_expired or not item.is_expired(at))
        )

    def should_compact(self, total_tokens: int) -> bool:
        """在达到策略阈值时要求执行上下文压缩。"""

        if total_tokens < 0:
            raise ValueError("total_tokens 不能小于 0")
        return total_tokens >= self.max_total_tokens * self.compaction_trigger_ratio


def _require_timezone(name: str, value: datetime) -> None:
    """统一要求上下文时间使用带时区 datetime。"""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须包含时区")
