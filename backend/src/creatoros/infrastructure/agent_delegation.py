"""子 Agent 委托任务存储与授权引用解析的 SQLAlchemy 适配器。"""

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from creatoros.application.agent_delegation import ResolvedDelegationInput
from creatoros.domain.agent_delegation import (
    DelegatedAgentRole,
    DelegationContextRef,
    DelegationInputKind,
    DelegationResult,
    DelegationStatus,
    DelegationTask,
)
from creatoros.domain.agent_runtime import AgentBudget, AgentUsage, JsonValue
from creatoros.domain.memory import StrategyMemoryStatus
from creatoros.domain.models import utc_now
from creatoros.infrastructure.context_database import context_chunks
from creatoros.infrastructure.database import (
    AgentArtifactModel,
    AgentDelegationResultModel,
    AgentDelegationTaskModel,
    AgentRunModel,
    AuditEventModel,
    EvidenceModel,
    StrategyMemoryModel,
)


class SQLAlchemyDelegationStore:
    """以独立表持久化委托信封、状态和结构化结果。"""

    def __init__(self, session: Session, workspace_id: str) -> None:
        """绑定数据库会话和不可由子 Agent 覆盖的租户。"""

        if not workspace_id.strip():
            raise ValueError("workspace_id 不能为空")
        self.session = session
        self.workspace_id = workspace_id
        self._set_tenant_context()

    def create(self, task: DelegationTask) -> DelegationTask:
        """按任务 ID 幂等创建，并拒绝相同 ID 的信封漂移。"""

        self._require_workspace(task.workspace_id)
        existing = self.session.get(AgentDelegationTaskModel, task.id)
        if existing is not None:
            current = self._to_task(existing)
            if _task_envelope(current) != _task_envelope(task):
                raise ValueError("相同委托任务 ID 的信封发生漂移")
            return current
        model = AgentDelegationTaskModel(
            id=task.id,
            workspace_id=self.workspace_id,
            parent_run_id=task.parent_run_id,
            parent_step_id=task.parent_step_id,
            role=task.role.value,
            objective=task.objective,
            input_refs_json=[_ref_payload(item) for item in task.input_refs],
            output_schema=task.output_schema,
            allowed_tools_json=list(task.allowed_tools),
            budget_json=asdict(task.budget),
            status=task.status.value,
            attempt=task.attempt,
            deadline_at=task.deadline_at,
            last_error=task.last_error,
            created_at=task.created_at,
            updated_at=task.updated_at,
        )
        self.session.add(model)
        self._audit("agent.delegation_requested", task.id, {"role": task.role.value})
        self.session.commit()
        return self._to_task(model)

    def save_task(self, task: DelegationTask) -> None:
        """保存任务状态，同时保持信封字段不可变。"""

        row = self._owned_task(task.id)
        if _task_envelope(self._to_task(row)) != _task_envelope(task):
            raise ValueError("委托状态更新不能修改任务信封")
        row.status = task.status.value
        row.attempt = task.attempt
        row.updated_at = task.updated_at
        row.last_error = task.last_error
        self._audit(
            "agent.delegation_status_changed",
            task.id,
            {"status": task.status.value},
        )
        self.session.commit()

    def complete(self, task: DelegationTask, result: DelegationResult) -> None:
        """原子保存 succeeded 状态和结果引用。"""

        if task.status is not DelegationStatus.SUCCEEDED:
            raise ValueError("只有 succeeded 委托允许保存结果")
        if result.task_id != task.id:
            raise ValueError("委托结果 task_id 不一致")
        row = self._owned_task(task.id)
        if _task_envelope(self._to_task(row)) != _task_envelope(task):
            raise ValueError("完成委托时任务信封发生漂移")
        existing = self.session.get(AgentDelegationResultModel, task.id)
        if existing is not None:
            if self._to_result(existing) != result:
                raise ValueError("相同委托任务 ID 的结果发生漂移")
            return
        row.status = task.status.value
        row.updated_at = task.updated_at
        row.last_error = None
        self.session.add(
            AgentDelegationResultModel(
                task_id=task.id,
                workspace_id=self.workspace_id,
                output_schema=result.output_schema,
                artifact_ids_json=list(result.artifact_ids),
                evidence_ids_json=list(result.evidence_ids),
                summary=result.summary,
                usage_json=asdict(result.usage),
                completed_at=result.completed_at,
                output_json=result.output_data,
            )
        )
        self._audit(
            "agent.delegation_completed",
            task.id,
            {"role": task.role.value},
        )
        self.session.commit()

    def load_result(self, task_id: str) -> DelegationResult | None:
        """读取当前工作空间已完成的委托结果。"""

        row = self.session.get(AgentDelegationResultModel, task_id)
        if row is None or row.workspace_id != self.workspace_id:
            return None
        return self._to_result(row)

    def _owned_task(self, task_id: str) -> AgentDelegationTaskModel:
        """读取任务并强制校验工作空间所有权。"""

        row = self.session.get(AgentDelegationTaskModel, task_id)
        if row is None or row.workspace_id != self.workspace_id:
            raise LookupError("委托任务不存在")
        return row

    def _to_task(self, row: AgentDelegationTaskModel) -> DelegationTask:
        """把任务 ORM 行还原为严格领域信封。"""

        return DelegationTask(
            id=row.id,
            workspace_id=row.workspace_id,
            parent_run_id=row.parent_run_id,
            parent_step_id=row.parent_step_id,
            role=DelegatedAgentRole(row.role),
            objective=row.objective,
            input_refs=tuple(_ref_from_payload(item) for item in row.input_refs_json),
            output_schema=row.output_schema,
            allowed_tools=tuple(row.allowed_tools_json),
            budget=AgentBudget(**row.budget_json),
            status=DelegationStatus(row.status),
            attempt=row.attempt,
            created_at=_aware(row.created_at),
            updated_at=_aware(row.updated_at),
            deadline_at=_aware_or_none(row.deadline_at),
            last_error=row.last_error,
        )

    def _to_result(self, row: AgentDelegationResultModel) -> DelegationResult:
        """把结果 ORM 行还原为结构化结果引用。"""

        return DelegationResult(
            task_id=row.task_id,
            output_schema=row.output_schema,
            artifact_ids=tuple(row.artifact_ids_json),
            evidence_ids=tuple(row.evidence_ids_json),
            summary=row.summary,
            usage=AgentUsage(**row.usage_json),
            completed_at=_aware(row.completed_at),
            output_data=cast(dict[str, JsonValue], row.output_json),
        )

    def _require_workspace(self, workspace_id: str) -> None:
        """拒绝委托调用方覆盖存储绑定租户。"""

        if workspace_id != self.workspace_id:
            raise ValueError("委托任务与存储工作空间不一致")

    def _audit(
        self,
        event_type: str,
        aggregate_id: str,
        payload: dict[str, str],
    ) -> None:
        """记录委托请求、状态变化和完成事实。"""

        self.session.add(
            AuditEventModel(
                id=str(uuid4()),
                workspace_id=self.workspace_id,
                event_type=event_type,
                actor_id="agent-runtime",
                aggregate_id=aggregate_id,
                payload_json=payload,
            )
        )

    def _set_tenant_context(self) -> None:
        """在 PostgreSQL 事务中设置 RLS 使用的工作空间上下文。"""

        if self.session.bind is not None and self.session.bind.dialect.name == "postgresql":
            self.session.execute(
                text("SELECT set_config('app.current_workspace_id', :workspace_id, true)"),
                {"workspace_id": self.workspace_id},
            )


class SQLAlchemyDelegationContextResolver:
    """按单条白名单引用解析租户内 Evidence、Context、Artifact 或 Memory。"""

    def __init__(self, session: Session, workspace_id: str) -> None:
        """绑定数据库会话和工作空间。"""

        if not workspace_id.strip():
            raise ValueError("workspace_id 不能为空")
        self.session = session
        self.workspace_id = workspace_id

    def resolve(
        self,
        workspace_id: str,
        context_ref: DelegationContextRef,
    ) -> ResolvedDelegationInput:
        """按引用类别解析单项载荷并再次执行租户和记忆状态校验。"""

        if workspace_id != self.workspace_id:
            raise ValueError("委托引用与解析器工作空间不一致")
        payload = self._resolve_payload(context_ref)
        return ResolvedDelegationInput(
            ref_id=context_ref.id,
            kind=context_ref.kind,
            payload=payload,
        )

    def _resolve_payload(self, context_ref: DelegationContextRef) -> dict[str, JsonValue]:
        """把单条引用解析为最小业务载荷。"""

        if context_ref.kind is DelegationInputKind.EVIDENCE:
            row = self._owned(EvidenceModel, context_ref.source_id)
            return {
                "id": row.id,
                "title": row.title,
                "content": row.content,
                "source_id": row.source_id,
                "observed_at": row.observed_at.isoformat(),
                "confidence": row.confidence,
            }
        if context_ref.kind is DelegationInputKind.ARTIFACT:
            row = self._owned(AgentArtifactModel, context_ref.source_id)
            return {
                "id": row.id,
                "name": row.name,
                "locator": row.locator,
                "media_type": row.media_type,
                "sha256": row.sha256,
            }
        if context_ref.kind is DelegationInputKind.STRATEGY_MEMORY:
            row = self._owned(StrategyMemoryModel, context_ref.source_id)
            if row.status != StrategyMemoryStatus.ACTIVE.value:
                raise ValueError("策略记忆不是 active 状态")
            if row.expires_at is not None and _aware(row.expires_at) <= utc_now():
                raise ValueError("策略记忆已经过期")
            return {
                "id": row.id,
                "content": row.content,
                "evidence_ids": cast(JsonValue, row.evidence_ids),
                "version": row.version,
                "confirmed_at": (row.confirmed_at.isoformat() if row.confirmed_at else None),
            }
        if context_ref.kind is DelegationInputKind.USER_BRIEF:
            row = self._owned(AgentRunModel, context_ref.source_id)
            profile = row.input_json.get("profile")
            if not isinstance(profile, dict):
                raise ValueError("父 Run 未保存可委托的用户 Brief")
            return {"profile": cast(JsonValue, profile)}
        if context_ref.kind is DelegationInputKind.DELEGATION_RESULT:
            row = self.session.get(AgentDelegationResultModel, context_ref.source_id)
            if row is None or row.workspace_id != self.workspace_id:
                raise LookupError("委托结果引用不存在")
            return {
                "task_id": row.task_id,
                "output_schema": row.output_schema,
                "summary": row.summary,
                "artifact_ids": cast(JsonValue, row.artifact_ids_json),
                "evidence_ids": cast(JsonValue, row.evidence_ids_json),
                "output_data": cast(JsonValue, row.output_json),
            }
        if context_ref.kind is DelegationInputKind.CONTEXT_ITEM:
            row = (
                self.session.execute(
                    select(context_chunks).where(
                        context_chunks.c.id == context_ref.source_id,
                        context_chunks.c.workspace_id == self.workspace_id,
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise LookupError("ContextItem 引用不存在")
            return {
                "id": cast(str, row["id"]),
                "content": cast(str, row["content"]),
                "source_kind": cast(str, row["source_kind"]),
                "source_id": cast(str, row["source_id"]),
                "observed_at": cast(datetime, row["observed_at"]).isoformat(),
            }
        raise ValueError(f"不支持的委托引用类别：{context_ref.kind.value}")

    def _owned(self, model_type: type[Any], object_id: str) -> Any:
        """读取 ORM 对象并强制校验工作空间所有权。"""

        row = self.session.get(model_type, object_id)
        if row is None or row.workspace_id != self.workspace_id:
            raise LookupError("委托引用不存在")
        return row


def _task_envelope(task: DelegationTask) -> tuple[object, ...]:
    """返回任务不可变信封字段供幂等漂移校验。"""

    return (
        task.workspace_id,
        task.parent_run_id,
        task.parent_step_id,
        task.role,
        task.objective,
        task.input_refs,
        task.output_schema,
        task.allowed_tools,
        task.budget,
        task.attempt,
        task.created_at,
        task.deadline_at,
    )


def _ref_payload(context_ref: DelegationContextRef) -> dict[str, JsonValue]:
    """把授权引用转换为 JSON 存储格式。"""

    return {
        "id": context_ref.id,
        "kind": context_ref.kind.value,
        "source_id": context_ref.source_id,
        "token_count": context_ref.token_count,
        "injection_reason": context_ref.injection_reason,
    }


def _ref_from_payload(payload: dict[str, Any]) -> DelegationContextRef:
    """把 JSON 存储格式还原为授权引用。"""

    return DelegationContextRef(
        id=str(payload["id"]),
        kind=DelegationInputKind(str(payload["kind"])),
        source_id=str(payload["source_id"]),
        token_count=int(payload["token_count"]),
        injection_reason=str(payload["injection_reason"]),
    )


def _aware(value: datetime) -> datetime:
    """把 SQLite 丢失时区的 UTC 时间恢复为带时区值。"""

    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _aware_or_none(value: datetime | None) -> datetime | None:
    """恢复可空 UTC 时间。"""

    return _aware(value) if value is not None else None
