"""与 Agent 线程运行态隔离的长期策略记忆领域契约。"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from creatoros.domain.models import utc_now


class MemoryCandidateStatus(StrEnum):
    """定义后台提取候选在人工决策前后的生命周期。"""

    PROPOSED = "proposed"
    MERGED = "merged"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    EXPIRED = "expired"


class StrategyMemoryStatus(StrEnum):
    """定义已经人工确认的长期策略记忆状态。"""

    ACTIVE = "active"
    REVOKED = "revoked"
    EXPIRED = "expired"
    SUPERSEDED = "superseded"


@dataclass(frozen=True, slots=True)
class MemoryCandidate:
    """保存后台从单个线程提取、但尚不能注入模型的策略候选。"""

    id: str
    workspace_id: str
    content: str
    evidence_ids: tuple[str, ...]
    source_thread_id: str
    source_run_id: str
    extraction_reason: str
    merge_key: str
    status: MemoryCandidateStatus = MemoryCandidateStatus.PROPOSED
    proposed_at: datetime = field(default_factory=utc_now)
    expires_at: datetime | None = None
    resolved_at: datetime | None = None
    resolution_id: str | None = None

    def __post_init__(self) -> None:
        """拒绝无来源、无证据或生命周期时间不一致的候选。"""

        for name, identifier in (
            ("id", self.id),
            ("workspace_id", self.workspace_id),
            ("content", self.content),
            ("source_thread_id", self.source_thread_id),
            ("source_run_id", self.source_run_id),
            ("extraction_reason", self.extraction_reason),
            ("merge_key", self.merge_key),
        ):
            if not identifier.strip():
                raise ValueError(f"{name} 不能为空")
        if not self.evidence_ids:
            raise ValueError("策略记忆候选必须包含证据 ID")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("evidence_ids 不能重复")
        _require_timezone("proposed_at", self.proposed_at)
        if self.expires_at is not None:
            _require_timezone("expires_at", self.expires_at)
            if self.expires_at <= self.proposed_at:
                raise ValueError("expires_at 必须晚于 proposed_at")
        if self.resolved_at is not None:
            _require_timezone("resolved_at", self.resolved_at)
            if self.resolved_at < self.proposed_at:
                raise ValueError("resolved_at 不能早于 proposed_at")
        resolved = self.status is not MemoryCandidateStatus.PROPOSED
        if resolved != (self.resolved_at is not None):
            raise ValueError("候选状态与 resolved_at 不一致")
        if resolved != (self.resolution_id is not None):
            raise ValueError("候选状态与 resolution_id 不一致")

    def is_expired(self, at: datetime) -> bool:
        """判断未决候选是否已越过后台清理期限。"""

        _require_timezone("at", at)
        return self.expires_at is not None and at >= self.expires_at

    def can_confirm(self, at: datetime) -> bool:
        """只有未决且未过期候选才能进入人工确认。"""

        return self.status is MemoryCandidateStatus.PROPOSED and not self.is_expired(at)


@dataclass(frozen=True, slots=True)
class StrategyMemory:
    """保存经人工确认后才能跨线程检索的长期策略结论。"""

    id: str
    workspace_id: str
    content: str
    evidence_ids: tuple[str, ...]
    source_candidate_ids: tuple[str, ...]
    merge_key: str
    confirmed_by: str
    confirmed_at: datetime
    status: StrategyMemoryStatus = StrategyMemoryStatus.ACTIVE
    version: int = 1
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    expires_at: datetime | None = None
    supersedes_memory_id: str | None = None

    def __post_init__(self) -> None:
        """要求长期记忆有确认人、证据、候选来源和一致的版本时间。"""

        for name, identifier in (
            ("id", self.id),
            ("workspace_id", self.workspace_id),
            ("content", self.content),
            ("merge_key", self.merge_key),
            ("confirmed_by", self.confirmed_by),
        ):
            if not identifier.strip():
                raise ValueError(f"{name} 不能为空")
        for name, values in (
            ("evidence_ids", self.evidence_ids),
            ("source_candidate_ids", self.source_candidate_ids),
        ):
            if not values:
                raise ValueError(f"{name} 不能为空")
            if len(set(values)) != len(values):
                raise ValueError(f"{name} 不能重复")
        if self.version <= 0:
            raise ValueError("version 必须大于 0")
        for name, timestamp in (
            ("confirmed_at", self.confirmed_at),
            ("created_at", self.created_at),
            ("updated_at", self.updated_at),
        ):
            _require_timezone(name, timestamp)
        if self.confirmed_at < self.created_at:
            raise ValueError("confirmed_at 不能早于 created_at")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at 不能早于 created_at")
        if self.expires_at is not None:
            _require_timezone("expires_at", self.expires_at)
            if self.expires_at <= self.confirmed_at:
                raise ValueError("expires_at 必须晚于 confirmed_at")
        if self.supersedes_memory_id is not None and not self.supersedes_memory_id.strip():
            raise ValueError("supersedes_memory_id 不能是空白字符串")

    def is_active(self, at: datetime) -> bool:
        """判断长期记忆是否可以安全注入新的 Agent 线程。"""

        _require_timezone("at", at)
        return self.status is StrategyMemoryStatus.ACTIVE and (
            self.expires_at is None or at < self.expires_at
        )


@dataclass(frozen=True, slots=True)
class MemoryMergePlan:
    """描述后台对同一 merge_key 候选进行确定性合并的建议。"""

    merge_key: str
    candidate_ids: tuple[str, ...]
    merged_content: str
    evidence_ids: tuple[str, ...]
    rationale: str

    def __post_init__(self) -> None:
        """要求合并计划可追溯到至少两个候选和非空证据。"""

        for name, value in (
            ("merge_key", self.merge_key),
            ("merged_content", self.merged_content),
            ("rationale", self.rationale),
        ):
            if not value.strip():
                raise ValueError(f"{name} 不能为空")
        if len(self.candidate_ids) < 2:
            raise ValueError("合并计划至少需要两个候选")
        if len(set(self.candidate_ids)) != len(self.candidate_ids):
            raise ValueError("candidate_ids 不能重复")
        if not self.evidence_ids:
            raise ValueError("evidence_ids 不能为空")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("evidence_ids 不能重复")


def _require_timezone(name: str, value: datetime) -> None:
    """要求记忆生命周期时间包含时区。"""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须包含时区")
