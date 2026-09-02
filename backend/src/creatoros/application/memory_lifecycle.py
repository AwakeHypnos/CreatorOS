"""策略记忆候选的后台提取、合并与过期编排。"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

from creatoros.domain.memory import MemoryCandidate, MemoryMergePlan
from creatoros.domain.models import utc_now


@dataclass(frozen=True, slots=True)
class MemoryExtractionInput:
    """限定后台提取器只能读取已完成线程的确认输出和证据引用。"""

    workspace_id: str
    source_thread_id: str
    source_run_id: str
    conclusions: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    extracted_at: datetime
    candidate_ttl_seconds: int = 1_209_600

    def __post_init__(self) -> None:
        """拒绝无来源、无证据、无结论或无效候选 TTL。"""

        for name, value in (
            ("workspace_id", self.workspace_id),
            ("source_thread_id", self.source_thread_id),
            ("source_run_id", self.source_run_id),
        ):
            if not value.strip():
                raise ValueError(f"{name} 不能为空")
        if not self.conclusions or any(not item.strip() for item in self.conclusions):
            raise ValueError("conclusions 必须包含非空结论")
        if not self.evidence_ids or any(not item.strip() for item in self.evidence_ids):
            raise ValueError("evidence_ids 必须包含非空证据 ID")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("evidence_ids 不能重复")
        if self.candidate_ttl_seconds <= 0:
            raise ValueError("candidate_ttl_seconds 必须大于 0")
        _require_timezone("extracted_at", self.extracted_at)


@dataclass(frozen=True, slots=True)
class ExtractedMemoryCandidate:
    """描述提取器建议写入候选表的单条结构化结论。"""

    content: str
    evidence_ids: tuple[str, ...]
    extraction_reason: str
    merge_key: str

    def __post_init__(self) -> None:
        """要求提取结果可追溯、可合并且不包含重复证据。"""

        for name, value in (
            ("content", self.content),
            ("extraction_reason", self.extraction_reason),
            ("merge_key", self.merge_key),
        ):
            if not value.strip():
                raise ValueError(f"{name} 不能为空")
        if not self.evidence_ids:
            raise ValueError("evidence_ids 不能为空")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("evidence_ids 不能重复")


@dataclass(frozen=True, slots=True)
class MemoryExpirationResult:
    """记录一次后台清理实际过期的候选与长期记忆数量。"""

    candidate_count: int
    memory_count: int

    def __post_init__(self) -> None:
        """拒绝不可能的负计数。"""

        if self.candidate_count < 0 or self.memory_count < 0:
            raise ValueError("过期计数不能小于 0")


class MemoryExtractorPort(Protocol):
    """隔离具体模型或确定性规则实现的候选提取器。"""

    async def extract(
        self,
        extraction_input: MemoryExtractionInput,
    ) -> Sequence[ExtractedMemoryCandidate]:
        """从受限线程结果中提取零到多条策略候选。"""

        ...


class MemoryMergerPort(Protocol):
    """隔离同一 merge_key 下候选内容的合并实现。"""

    async def plan_merge(
        self,
        merge_key: str,
        candidates: Sequence[MemoryCandidate],
    ) -> MemoryMergePlan:
        """为至少两个未决候选生成保留证据的合并计划。"""

        ...


class MemoryLifecycleStore(Protocol):
    """声明后台记忆生命周期需要的确定性持久化操作。"""

    def save_candidate(self, candidate: MemoryCandidate) -> MemoryCandidate:
        """幂等保存单条候选并返回数据库当前值。"""

        ...

    def list_pending_candidates(self, workspace_id: str) -> Sequence[MemoryCandidate]:
        """返回当前工作空间全部未决且未过期候选。"""

        ...

    def apply_merge(
        self,
        plan: MemoryMergePlan,
        merged_candidate: MemoryCandidate,
        *,
        resolved_at: datetime,
    ) -> MemoryCandidate:
        """原子保存合并候选并解析所有来源候选。"""

        ...

    def expire(self, workspace_id: str, *, at: datetime) -> MemoryExpirationResult:
        """确定性过期候选和长期记忆。"""

        ...


class MemoryLifecycleService:
    """编排后台候选提取、同键合并和 TTL 清理。"""

    def __init__(
        self,
        store: MemoryLifecycleStore,
        extractor: MemoryExtractorPort,
        merger: MemoryMergerPort,
    ) -> None:
        """注入持久化、提取与合并端口。"""

        self.store = store
        self.extractor = extractor
        self.merger = merger

    async def extract_candidates(
        self,
        extraction_input: MemoryExtractionInput,
    ) -> tuple[MemoryCandidate, ...]:
        """提取并幂等保存候选，绝不创建可注入的长期记忆。"""

        extracted = await self.extractor.extract(extraction_input)
        source_evidence = set(extraction_input.evidence_ids)
        merge_keys: set[str] = set()
        candidates: list[MemoryCandidate] = []
        for item in extracted:
            if not set(item.evidence_ids) <= source_evidence:
                raise ValueError("提取器返回了线程输入之外的证据 ID")
            if item.merge_key in merge_keys:
                raise ValueError("单次提取不能返回重复 merge_key")
            merge_keys.add(item.merge_key)
            candidate = MemoryCandidate(
                id=_candidate_id(
                    extraction_input.workspace_id,
                    extraction_input.source_run_id,
                    item.merge_key,
                ),
                workspace_id=extraction_input.workspace_id,
                content=item.content,
                evidence_ids=item.evidence_ids,
                source_thread_id=extraction_input.source_thread_id,
                source_run_id=extraction_input.source_run_id,
                extraction_reason=item.extraction_reason,
                merge_key=item.merge_key,
                proposed_at=extraction_input.extracted_at,
                expires_at=extraction_input.extracted_at
                + timedelta(seconds=extraction_input.candidate_ttl_seconds),
            )
            candidates.append(self.store.save_candidate(candidate))
        return tuple(candidates)

    async def merge_pending(
        self,
        workspace_id: str,
        *,
        merged_at: datetime | None = None,
        candidate_ttl_seconds: int = 1_209_600,
    ) -> tuple[MemoryCandidate, ...]:
        """按 merge_key 合并多个未决候选，合并结果仍需人工确认。"""

        if not workspace_id.strip():
            raise ValueError("workspace_id 不能为空")
        if candidate_ttl_seconds <= 0:
            raise ValueError("candidate_ttl_seconds 必须大于 0")
        at = merged_at or utc_now()
        _require_timezone("merged_at", at)
        grouped: dict[str, list[MemoryCandidate]] = defaultdict(list)
        for candidate in self.store.list_pending_candidates(workspace_id):
            if candidate.workspace_id != workspace_id:
                raise ValueError("候选仓储返回了其他工作空间数据")
            if candidate.can_confirm(at):
                grouped[candidate.merge_key].append(candidate)

        merged_candidates: list[MemoryCandidate] = []
        for merge_key, candidates in sorted(grouped.items()):
            if len(candidates) < 2:
                continue
            ordered = tuple(sorted(candidates, key=lambda item: item.id))
            plan = await self.merger.plan_merge(merge_key, ordered)
            if set(plan.candidate_ids) != {item.id for item in ordered}:
                raise ValueError("合并计划没有完整覆盖来源候选")
            source_evidence = {evidence for item in ordered for evidence in item.evidence_ids}
            if not set(plan.evidence_ids) <= source_evidence:
                raise ValueError("合并计划包含来源候选之外的证据 ID")
            merge_run_id = _merge_run_id(workspace_id, merge_key, plan.candidate_ids)
            merged_candidate = MemoryCandidate(
                id=_candidate_id(workspace_id, merge_run_id, merge_key),
                workspace_id=workspace_id,
                content=plan.merged_content,
                evidence_ids=plan.evidence_ids,
                source_thread_id="memory-merge",
                source_run_id=merge_run_id,
                extraction_reason=plan.rationale,
                merge_key=merge_key,
                proposed_at=at,
                expires_at=at + timedelta(seconds=candidate_ttl_seconds),
            )
            merged_candidates.append(self.store.apply_merge(plan, merged_candidate, resolved_at=at))
        return tuple(merged_candidates)

    def expire(
        self,
        workspace_id: str,
        *,
        at: datetime | None = None,
    ) -> MemoryExpirationResult:
        """在不调用模型的情况下执行候选和长期记忆过期。"""

        if not workspace_id.strip():
            raise ValueError("workspace_id 不能为空")
        expires_at = at or utc_now()
        _require_timezone("at", expires_at)
        return self.store.expire(workspace_id, at=expires_at)


def _candidate_id(workspace_id: str, source_run_id: str, merge_key: str) -> str:
    """为同一 Run 和合并键生成可重放的稳定候选 ID。"""

    value = f"creatoros://memory-candidate/{workspace_id}/{source_run_id}/{merge_key}"
    return str(uuid5(NAMESPACE_URL, value))


def _merge_run_id(
    workspace_id: str,
    merge_key: str,
    candidate_ids: Sequence[str],
) -> str:
    """为同一组候选生成稳定的后台合并 Run ID。"""

    value = f"creatoros://memory-merge/{workspace_id}/{merge_key}/{'/'.join(candidate_ids)}"
    return str(uuid5(NAMESPACE_URL, value))


def _require_timezone(name: str, value: datetime) -> None:
    """要求后台记忆时间包含时区。"""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须包含时区")
