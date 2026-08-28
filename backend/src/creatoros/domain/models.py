"""与框架和存储无关的 CreatorOS 领域类型。"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any


class CapabilityName(StrEnum):
    """平台连接器可声明的稳定能力名称。"""

    ACCOUNT_PROFILE_READ = "ACCOUNT_PROFILE_READ"
    ACCOUNT_METRICS_READ = "ACCOUNT_METRICS_READ"
    OWN_CONTENT_READ = "OWN_CONTENT_READ"
    CONTENT_METRICS_READ = "CONTENT_METRICS_READ"
    TREND_DISCOVERY = "TREND_DISCOVERY"
    BENCHMARK_DISCOVERY = "BENCHMARK_DISCOVERY"
    MEDIA_UPLOAD = "MEDIA_UPLOAD"
    DRAFT_CREATE = "DRAFT_CREATE"
    IMMEDIATE_PUBLISH = "IMMEDIATE_PUBLISH"
    SCHEDULED_PUBLISH = "SCHEDULED_PUBLISH"
    PUBLISH_STATUS_READ = "PUBLISH_STATUS_READ"
    WEBHOOK_EVENTS = "WEBHOOK_EVENTS"
    COMMENT_READ = "COMMENT_READ"
    MANUAL_EXPORT_IMPORT = "MANUAL_EXPORT_IMPORT"


class CapabilitySupport(StrEnum):
    """能力在当前连接实例上的可用状态。"""

    VERIFIED = "verified"
    CONDITIONAL = "conditional"
    MANUAL = "manual"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


class CapabilitySource(StrEnum):
    """能力实际执行所依赖的来源。"""

    OFFICIAL_API = "official_api"
    OFFICIAL_SDK = "official_sdk"
    FILE_IMPORT = "file_import"
    MANUAL_HANDOFF = "manual_handoff"


class DataSourceType(StrEnum):
    """业务数据和证据的来源分类。"""

    OFFICIAL_API = "official_api"
    USER_IMPORT = "user_import"
    LICENSED = "licensed"
    FIXTURE = "fixture"


class AIRunStatus(StrEnum):
    """AI 工作流的生命周期状态。"""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class PublicationState(StrEnum):
    """发布计划的确定性状态。"""

    DRAFT = "Draft"
    AWAITING_APPROVAL = "AwaitingApproval"
    READY = "Ready"
    MANUAL_HANDOFF = "ManualHandoff"
    SUBMITTING = "Submitting"
    DRAFT_CREATED = "DraftCreated"
    UNKNOWN = "Unknown"
    RECONCILING = "Reconciling"
    PUBLISHED = "Published"
    FAILED = "Failed"
    CANCELED = "Canceled"


@dataclass(frozen=True, slots=True)
class CapabilitySnapshot:
    """记录单个连接在某个时间点经过验证的能力事实。"""

    capability: CapabilityName
    support: CapabilitySupport
    source: CapabilitySource
    verified_at: datetime
    expires_at: datetime | None = None
    required_scopes: tuple[str, ...] = ()
    constraints: dict[str, Any] = field(default_factory=dict)
    reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class DataProvenance:
    """描述一条外部事实或指标如何进入系统。"""

    source_type: DataSourceType
    source_id: str
    observed_at: datetime
    raw_batch_id: str | None = None


@dataclass(frozen=True, slots=True)
class EvidenceContract:
    """约束 AI 建议必须提供的结论、证据和局限。"""

    conclusion: str
    evidence_ids: tuple[str, ...]
    confidence: str
    assumptions: tuple[str, ...]
    limitations: tuple[str, ...]
    recommended_actions: tuple[str, ...]


def utc_now() -> datetime:
    """生成带 UTC 时区的当前时间，供领域和基础设施统一使用。"""

    return datetime.now(UTC)
