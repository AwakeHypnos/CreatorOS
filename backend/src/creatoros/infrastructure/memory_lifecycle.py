"""策略记忆后台生命周期的 SQLAlchemy 持久化适配器。"""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from creatoros.application.memory_lifecycle import MemoryExpirationResult
from creatoros.domain.memory import (
    MemoryCandidate,
    MemoryCandidateStatus,
    MemoryMergePlan,
    StrategyMemoryStatus,
)
from creatoros.infrastructure.database import (
    AuditEventModel,
    StrategyMemoryCandidateModel,
    StrategyMemoryModel,
)


class SQLAlchemyMemoryLifecycleStore:
    """以单事务保存候选、合并解析和 TTL 过期事实。"""

    def __init__(self, session: Session, workspace_id: str) -> None:
        """绑定数据库会话和服务端确定的工作空间。"""

        if not workspace_id.strip():
            raise ValueError("workspace_id 不能为空")
        self.session = session
        self.workspace_id = workspace_id
        self._set_tenant_context()

    def save_candidate(self, candidate: MemoryCandidate) -> MemoryCandidate:
        """按稳定候选 ID 幂等写入，并拒绝重放内容漂移。"""

        self._require_workspace(candidate.workspace_id)
        existing = self.session.get(StrategyMemoryCandidateModel, candidate.id)
        if existing is not None:
            if existing.workspace_id != self.workspace_id:
                raise ValueError("候选 ID 已被其他工作空间占用")
            current = self._to_candidate(existing)
            if current != candidate:
                raise ValueError("相同候选 ID 的内容发生漂移")
            return current
        model = StrategyMemoryCandidateModel(
            id=candidate.id,
            workspace_id=self.workspace_id,
            content=candidate.content,
            evidence_ids=list(candidate.evidence_ids),
            source_thread_id=candidate.source_thread_id,
            source_run_id=candidate.source_run_id,
            extraction_reason=candidate.extraction_reason,
            merge_key=candidate.merge_key,
            status=candidate.status.value,
            proposed_at=candidate.proposed_at,
            expires_at=candidate.expires_at,
            resolved_at=candidate.resolved_at,
            resolution_id=candidate.resolution_id,
        )
        self.session.add(model)
        self._audit("strategy_memory.candidate_extracted", candidate.id)
        self.session.commit()
        return self._to_candidate(model)

    def list_pending_candidates(self, workspace_id: str) -> tuple[MemoryCandidate, ...]:
        """按提出时间返回当前工作空间全部未决候选。"""

        self._require_workspace(workspace_id)
        rows = self.session.scalars(
            select(StrategyMemoryCandidateModel)
            .where(
                StrategyMemoryCandidateModel.workspace_id == self.workspace_id,
                StrategyMemoryCandidateModel.status == MemoryCandidateStatus.PROPOSED.value,
            )
            .order_by(
                StrategyMemoryCandidateModel.proposed_at,
                StrategyMemoryCandidateModel.id,
            )
        )
        return tuple(self._to_candidate(row) for row in rows)

    def apply_merge(
        self,
        plan: MemoryMergePlan,
        merged_candidate: MemoryCandidate,
        *,
        resolved_at: datetime,
    ) -> MemoryCandidate:
        """原子保存合并结果，并将所有来源候选解析到新候选。"""

        self._require_workspace(merged_candidate.workspace_id)
        _require_timezone("resolved_at", resolved_at)
        existing = self.session.get(StrategyMemoryCandidateModel, merged_candidate.id)
        if existing is not None:
            if existing.workspace_id != self.workspace_id:
                raise ValueError("合并候选 ID 已被其他工作空间占用")
            return self._to_candidate(existing)
        source_rows: list[StrategyMemoryCandidateModel] = []
        for candidate_id in plan.candidate_ids:
            row = self.session.get(StrategyMemoryCandidateModel, candidate_id)
            if row is None or row.workspace_id != self.workspace_id:
                raise LookupError("合并来源候选不存在")
            if row.status != MemoryCandidateStatus.PROPOSED.value:
                raise ValueError("只有未决候选允许合并")
            source_rows.append(row)
        model = StrategyMemoryCandidateModel(
            id=merged_candidate.id,
            workspace_id=self.workspace_id,
            content=merged_candidate.content,
            evidence_ids=list(merged_candidate.evidence_ids),
            source_thread_id=merged_candidate.source_thread_id,
            source_run_id=merged_candidate.source_run_id,
            extraction_reason=merged_candidate.extraction_reason,
            merge_key=merged_candidate.merge_key,
            status=merged_candidate.status.value,
            proposed_at=merged_candidate.proposed_at,
            expires_at=merged_candidate.expires_at,
            resolved_at=merged_candidate.resolved_at,
            resolution_id=merged_candidate.resolution_id,
        )
        self.session.add(model)
        for row in source_rows:
            row.status = MemoryCandidateStatus.MERGED.value
            row.resolved_at = resolved_at
            row.resolution_id = model.id
        self._audit("strategy_memory.candidates_merged", model.id)
        self.session.commit()
        return self._to_candidate(model)

    def expire(self, workspace_id: str, *, at: datetime) -> MemoryExpirationResult:
        """确定性标记到期候选和长期记忆，不调用模型。"""

        self._require_workspace(workspace_id)
        _require_timezone("at", at)
        candidates = list(
            self.session.scalars(
                select(StrategyMemoryCandidateModel).where(
                    StrategyMemoryCandidateModel.workspace_id == self.workspace_id,
                    StrategyMemoryCandidateModel.status == MemoryCandidateStatus.PROPOSED.value,
                    StrategyMemoryCandidateModel.expires_at.is_not(None),
                    StrategyMemoryCandidateModel.expires_at <= at,
                )
            )
        )
        memories = list(
            self.session.scalars(
                select(StrategyMemoryModel).where(
                    StrategyMemoryModel.workspace_id == self.workspace_id,
                    StrategyMemoryModel.status == StrategyMemoryStatus.ACTIVE.value,
                    StrategyMemoryModel.expires_at.is_not(None),
                    StrategyMemoryModel.expires_at <= at,
                )
            )
        )
        for candidate in candidates:
            candidate.status = MemoryCandidateStatus.EXPIRED.value
            candidate.resolved_at = at
            candidate.resolution_id = "ttl-expired"
        for memory in memories:
            memory.status = StrategyMemoryStatus.EXPIRED.value
            memory.updated_at = at
        if candidates or memories:
            self._audit(
                "strategy_memory.expired",
                None,
                {
                    "candidate_count": len(candidates),
                    "memory_count": len(memories),
                },
            )
        self.session.commit()
        return MemoryExpirationResult(len(candidates), len(memories))

    def _to_candidate(self, row: StrategyMemoryCandidateModel) -> MemoryCandidate:
        """把 ORM 行还原为严格候选领域对象。"""

        return MemoryCandidate(
            id=row.id,
            workspace_id=row.workspace_id,
            content=row.content,
            evidence_ids=tuple(row.evidence_ids),
            source_thread_id=row.source_thread_id,
            source_run_id=row.source_run_id,
            extraction_reason=row.extraction_reason,
            merge_key=row.merge_key,
            status=MemoryCandidateStatus(row.status),
            proposed_at=_aware(row.proposed_at),
            expires_at=_aware_or_none(row.expires_at),
            resolved_at=_aware_or_none(row.resolved_at),
            resolution_id=row.resolution_id,
        )

    def _require_workspace(self, workspace_id: str) -> None:
        """拒绝端口调用方覆盖已绑定租户。"""

        if workspace_id != self.workspace_id:
            raise ValueError("记忆生命周期请求与存储工作空间不一致")

    def _audit(
        self,
        event_type: str,
        aggregate_id: str | None,
        payload: dict[str, int] | None = None,
    ) -> None:
        """记录后台候选写入、合并和过期事实。"""

        self.session.add(
            AuditEventModel(
                id=str(uuid4()),
                workspace_id=self.workspace_id,
                event_type=event_type,
                actor_id="memory-worker",
                aggregate_id=aggregate_id,
                payload_json=payload or {},
            )
        )

    def _set_tenant_context(self) -> None:
        """在 PostgreSQL 事务中设置 RLS 使用的工作空间上下文。"""

        if self.session.bind is not None and self.session.bind.dialect.name == "postgresql":
            self.session.execute(
                text("SELECT set_config('app.current_workspace_id', :workspace_id, true)"),
                {"workspace_id": self.workspace_id},
            )


def _aware(value: datetime) -> datetime:
    """把 SQLite 丢失时区的 UTC 时间恢复为带时区值。"""

    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _aware_or_none(value: datetime | None) -> datetime | None:
    """恢复可空 UTC 时间。"""

    return _aware(value) if value is not None else None


def _require_timezone(name: str, value: datetime) -> None:
    """要求后台持久化时间包含时区。"""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须包含时区")
