"""CreatorOS 应用端口的 SQLAlchemy 持久化实现。"""

from statistics import median
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from creatoros.domain.memory import MemoryCandidateStatus, StrategyMemoryStatus
from creatoros.domain.models import CapabilitySnapshot, PublicationState, utc_now
from creatoros.infrastructure.database import (
    AccountIntelligenceSnapshotModel,
    AIRunModel,
    AuditEventModel,
    ConnectionCapabilityModel,
    ContentItemModel,
    ContentVariantModel,
    ContentVersionModel,
    CreatorProfileModel,
    EvidenceModel,
    MetricObservationModel,
    OutboxEventModel,
    PlatformConnectionModel,
    PublicationPlanModel,
    StrategyMemoryCandidateModel,
    StrategyMemoryModel,
    WorkspaceModel,
)


class SQLAlchemyRepository:
    """为纵向 MVP 提供显式租户过滤的持久化操作。"""

    def __init__(self, session: Session, workspace_id: str) -> None:
        """绑定请求会话和不可由模型覆盖的工作空间。"""

        self.session = session
        self.workspace_id = workspace_id
        self._set_tenant_context()

    def ensure_workspace(self, name: str = "CreatorOS Demo") -> WorkspaceModel:
        """确保演示工作空间存在，并返回当前租户实体。"""

        workspace = self.session.get(WorkspaceModel, self.workspace_id)
        if workspace is None:
            workspace = WorkspaceModel(id=self.workspace_id, name=name)
            self.session.add(workspace)
            self.session.commit()
        return workspace

    def save_profile(self, payload: dict[str, Any]) -> CreatorProfileModel:
        """创建或更新当前工作空间的创作者画像。"""

        profile = self.session.scalar(
            select(CreatorProfileModel).where(CreatorProfileModel.workspace_id == self.workspace_id)
        )
        if profile is None:
            profile = CreatorProfileModel(
                id=str(uuid4()),
                workspace_id=self.workspace_id,
                **payload,
            )
            self.session.add(profile)
        else:
            for key, value in payload.items():
                setattr(profile, key, value)
            profile.version += 1
            profile.updated_at = utc_now()
        self._audit("profile.saved", "demo-admin", profile.id, {"version": profile.version})
        self.session.commit()
        return profile

    def get_profile(self) -> CreatorProfileModel | None:
        """读取当前工作空间的创作者画像。"""

        return self.session.scalar(
            select(CreatorProfileModel).where(CreatorProfileModel.workspace_id == self.workspace_id)
        )

    def save_account_intelligence_snapshot(
        self, payload: dict[str, Any]
    ) -> AccountIntelligenceSnapshotModel:
        """保存账号情报快照并审计实际使用的数据来源。"""

        snapshot = AccountIntelligenceSnapshotModel(
            id=str(uuid4()),
            workspace_id=self.workspace_id,
            **payload,
        )
        self.session.add(snapshot)
        self._audit(
            "account_intelligence.snapshot.created",
            "demo-admin",
            snapshot.id,
            {
                "platform": snapshot.platform,
                "status": snapshot.status,
                "source_count": len(snapshot.source_records_json),
            },
        )
        self.session.commit()
        return snapshot

    def get_account_intelligence_snapshot(
        self, snapshot_id: str
    ) -> AccountIntelligenceSnapshotModel:
        """读取属于当前工作空间的账号情报快照。"""

        return cast(
            AccountIntelligenceSnapshotModel,
            self._owned(AccountIntelligenceSnapshotModel, snapshot_id),
        )

    def add_evidence(self, payload: dict[str, Any]) -> EvidenceModel:
        """保存带来源和观测时间的证据记录。"""

        evidence = EvidenceModel(id=str(uuid4()), workspace_id=self.workspace_id, **payload)
        self.session.add(evidence)
        self._audit(
            "evidence.imported",
            "demo-admin",
            evidence.id,
            {"source_type": evidence.source_type, "source_id": evidence.source_id},
        )
        self.session.commit()
        return evidence

    def list_evidence(self) -> list[EvidenceModel]:
        """按观测时间倒序返回当前工作空间的证据。"""

        return list(
            self.session.scalars(
                select(EvidenceModel)
                .where(EvidenceModel.workspace_id == self.workspace_id)
                .order_by(EvidenceModel.observed_at.desc())
            )
        )

    def create_ai_run(
        self,
        provider: str,
        input_json: dict[str, Any],
        evidence_ids: list[str],
    ) -> AIRunModel:
        """创建运行中的 AI 工作流记录。"""

        run = AIRunModel(
            id=str(uuid4()),
            workspace_id=self.workspace_id,
            status="running",
            provider=provider,
            workflow_version="vertical-mvp-v1",
            input_json=input_json,
            evidence_ids=evidence_ids,
        )
        self.session.add(run)
        self._audit("ai.run.started", "demo-admin", run.id, {"provider": provider})
        self.session.commit()
        return run

    def complete_ai_run(
        self,
        run_id: str,
        output_json: dict[str, Any],
        cost_usd: float = 0.0,
    ) -> AIRunModel:
        """把 AI 工作流标记为成功并保存结构化输出。"""

        run = self._owned(AIRunModel, run_id)
        run.status = "succeeded"
        run.output_json = output_json
        run.cost_usd = cost_usd
        run.completed_at = utc_now()
        self._audit("ai.run.succeeded", "system", run.id, {"cost_usd": cost_usd})
        self.session.commit()
        return run

    def fail_ai_run(self, run_id: str, error_message: str) -> AIRunModel:
        """记录工作流失败，但不把内部异常暴露为模型事实。"""

        run = self._owned(AIRunModel, run_id)
        run.status = "failed"
        run.error_message = error_message
        run.completed_at = utc_now()
        self._audit("ai.run.failed", "system", run.id, {"error": error_message[:200]})
        self.session.commit()
        return run

    def get_ai_run(self, run_id: str) -> AIRunModel:
        """读取属于当前工作空间的 AI Run。"""

        return self._owned(AIRunModel, run_id)

    def create_content_bundle(
        self,
        topic: str,
        canonical_text: str,
        fact_list: list[str],
        variants: dict[str, dict[str, Any]],
        risk_status: str,
        risk_items: list[dict[str, Any]],
        *,
        content_id: str | None = None,
    ) -> ContentItemModel:
        """在一个事务中保存内容包，并按显式 ID 保证重放幂等。"""

        if content_id is not None and not content_id.strip():
            raise ValueError("content_id 不能为空")
        target_id = content_id or str(uuid4())
        existing = self.session.get(ContentItemModel, target_id)
        if existing is not None:
            if existing.workspace_id != self.workspace_id:
                raise LookupError("对象不存在")
            if not self._content_bundle_matches(
                existing,
                topic=topic,
                canonical_text=canonical_text,
                fact_list=fact_list,
                variants=variants,
                risk_status=risk_status,
                risk_items=risk_items,
            ):
                raise ValueError("相同 content_id 已关联不同内容")
            return existing

        content = ContentItemModel(
            id=target_id,
            workspace_id=self.workspace_id,
            topic=topic,
            risk_status=risk_status,
            risk_items=risk_items,
        )
        version = ContentVersionModel(
            id=str(uuid4()),
            workspace_id=self.workspace_id,
            content_item_id=content.id,
            version=1,
            canonical_text=canonical_text,
            fact_list=fact_list,
        )
        self.session.add_all([content, version])
        for platform, item in variants.items():
            self.session.add(
                ContentVariantModel(
                    id=str(uuid4()),
                    workspace_id=self.workspace_id,
                    content_item_id=content.id,
                    version=1,
                    platform=platform,
                    title=item["title"],
                    body=item["body"],
                    tags=item.get("tags", []),
                )
            )
        self._audit("content.created", "system", content.id, {"risk_status": risk_status})
        self.session.commit()
        return content

    def _content_bundle_matches(
        self,
        content: ContentItemModel,
        *,
        topic: str,
        canonical_text: str,
        fact_list: list[str],
        variants: dict[str, dict[str, Any]],
        risk_status: str,
        risk_items: list[dict[str, Any]],
    ) -> bool:
        """校验幂等重放没有用同一 ID 覆盖不同业务内容。"""

        if content.current_version != 1:
            return False
        version = self.get_current_version(content.id)
        current_variants = {
            item.platform: {
                "title": item.title,
                "body": item.body,
                "tags": item.tags,
            }
            for item in self.list_variants(content.id, version=1)
        }
        expected_variants = {
            platform: {
                "title": item["title"],
                "body": item["body"],
                "tags": item.get("tags", []),
            }
            for platform, item in variants.items()
        }
        return (
            content.topic == topic
            and content.risk_status == risk_status
            and content.risk_items == risk_items
            and version.canonical_text == canonical_text
            and version.fact_list == fact_list
            and current_variants == expected_variants
        )

    def get_content(self, content_id: str) -> ContentItemModel:
        """读取当前工作空间的内容聚合根。"""

        return self._owned(ContentItemModel, content_id)

    def get_current_version(self, content_id: str) -> ContentVersionModel:
        """读取内容聚合根指向的当前母版版本。"""

        content = self.get_content(content_id)
        version = self.session.scalar(
            select(ContentVersionModel).where(
                ContentVersionModel.workspace_id == self.workspace_id,
                ContentVersionModel.content_item_id == content_id,
                ContentVersionModel.version == content.current_version,
            )
        )
        if version is None:
            raise LookupError("内容版本不存在")
        return version

    def list_variants(
        self, content_id: str, version: int | None = None
    ) -> list[ContentVariantModel]:
        """读取指定内容版本的全部平台变体。"""

        content = self.get_content(content_id)
        target_version = version or content.current_version
        return list(
            self.session.scalars(
                select(ContentVariantModel).where(
                    ContentVariantModel.workspace_id == self.workspace_id,
                    ContentVariantModel.content_item_id == content_id,
                    ContentVariantModel.version == target_version,
                )
            )
        )

    def edit_content(
        self,
        content_id: str,
        canonical_text: str,
        locked_sections: list[str],
        risk_status: str,
        risk_items: list[dict[str, Any]],
    ) -> ContentItemModel:
        """创建新内容版本，并强制使旧审批失效。"""

        content = self.get_content(content_id)
        previous = self.get_current_version(content_id)
        content.current_version += 1
        content.approved_version = None
        content.risk_status = risk_status
        content.risk_items = risk_items
        content.updated_at = utc_now()
        version = ContentVersionModel(
            id=str(uuid4()),
            workspace_id=self.workspace_id,
            content_item_id=content.id,
            version=content.current_version,
            canonical_text=canonical_text,
            fact_list=previous.fact_list,
            locked_sections=locked_sections,
        )
        self.session.add(version)
        for old_variant in self.list_variants(content_id, previous.version):
            self.session.add(
                ContentVariantModel(
                    id=str(uuid4()),
                    workspace_id=self.workspace_id,
                    content_item_id=content.id,
                    version=content.current_version,
                    platform=old_variant.platform,
                    title=old_variant.title,
                    body=old_variant.body,
                    tags=old_variant.tags,
                )
            )
        self._audit(
            "content.version.created",
            "demo-admin",
            content.id,
            {"version": content.current_version, "approval_invalidated": True},
        )
        self.session.commit()
        return content

    def create_publication_plan(
        self,
        content: ContentItemModel,
        platform: str,
        account_id: str,
        mode: str,
        idempotency_key: str,
        handoff_package: dict[str, Any],
    ) -> tuple[PublicationPlanModel, bool]:
        """按业务幂等键创建发布计划，重复请求返回原记录。"""

        existing = self.session.scalar(
            select(PublicationPlanModel).where(
                PublicationPlanModel.workspace_id == self.workspace_id,
                PublicationPlanModel.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            return existing, False
        plan = PublicationPlanModel(
            id=str(uuid4()),
            workspace_id=self.workspace_id,
            content_item_id=content.id,
            content_version=content.current_version,
            platform=platform,
            account_id=account_id,
            mode=mode,
            state=PublicationState.AWAITING_APPROVAL.value,
            idempotency_key=idempotency_key,
            handoff_package=handoff_package,
        )
        self.session.add(plan)
        self._audit("publication.plan.created", "demo-admin", plan.id, {"mode": mode})
        self.session.commit()
        return plan, True

    def get_publication_plan(self, plan_id: str) -> PublicationPlanModel:
        """读取当前工作空间的发布计划。"""

        return self._owned(PublicationPlanModel, plan_id)

    def approve_publication_plan(self, plan_id: str, actor_id: str) -> PublicationPlanModel:
        """批准仍指向当前安全内容版本的发布计划。"""

        plan = self.get_publication_plan(plan_id)
        content = self.get_content(plan.content_item_id)
        if content.risk_status != "passed":
            raise ValueError("内容未通过风险审核")
        if content.current_version != plan.content_version:
            raise ValueError("内容已修改，发布计划需要重新创建")
        plan.approved_by = actor_id
        plan.state = PublicationState.READY.value
        plan.updated_at = utc_now()
        content.approved_version = content.current_version
        self._audit("publication.plan.approved", actor_id, plan.id, {})
        self.session.commit()
        return plan

    def enqueue_publication(self, plan_id: str) -> PublicationPlanModel:
        """把已批准发布计划和 Outbox 事件写入同一事务。"""

        plan = self.get_publication_plan(plan_id)
        if plan.state != PublicationState.READY.value:
            raise ValueError("发布计划尚未批准或状态不可执行")
        plan.state = PublicationState.SUBMITTING.value
        plan.updated_at = utc_now()
        self.session.add(
            OutboxEventModel(
                id=str(uuid4()),
                workspace_id=self.workspace_id,
                event_type="publication.execute",
                aggregate_id=plan.id,
                payload_json={"publication_plan_id": plan.id},
            )
        )
        self._audit("publication.enqueued", "demo-admin", plan.id, {})
        self.session.commit()
        return plan

    def update_publication(
        self,
        plan_id: str,
        state: PublicationState,
        *,
        remote_id: str | None = None,
        error_message: str | None = None,
    ) -> PublicationPlanModel:
        """由确定性执行器更新发布状态和远端结果。"""

        plan = self.get_publication_plan(plan_id)
        plan.state = state.value
        plan.remote_id = remote_id or plan.remote_id
        plan.error_message = error_message
        plan.updated_at = utc_now()
        self._audit(
            "publication.state.changed",
            "system",
            plan.id,
            {"state": state.value, "has_remote_id": bool(plan.remote_id)},
        )
        self.session.commit()
        return plan

    def add_metric(self, payload: dict[str, Any]) -> MetricObservationModel:
        """保存一条可追溯的原始指标观测。"""

        metric = MetricObservationModel(id=str(uuid4()), workspace_id=self.workspace_id, **payload)
        self.session.add(metric)
        self._audit(
            "metric.imported",
            "demo-admin",
            metric.id,
            {"source_type": metric.source_type, "metric_name": metric.metric_name},
        )
        self.session.commit()
        return metric

    def metric_review(self, content_id: str, metric_name: str) -> dict[str, Any]:
        """按同账号同平台同指标历史中位数生成可解释复盘。"""

        current = self.session.scalar(
            select(MetricObservationModel)
            .where(
                MetricObservationModel.workspace_id == self.workspace_id,
                MetricObservationModel.content_id == content_id,
                MetricObservationModel.metric_name == metric_name,
            )
            .order_by(MetricObservationModel.observed_at.desc())
        )
        if current is None:
            raise LookupError("当前内容缺少目标指标")
        history = list(
            self.session.scalars(
                select(MetricObservationModel).where(
                    MetricObservationModel.workspace_id == self.workspace_id,
                    MetricObservationModel.account_id == current.account_id,
                    MetricObservationModel.platform == current.platform,
                    MetricObservationModel.metric_name == metric_name,
                    MetricObservationModel.content_id != content_id,
                )
            )
        )
        baseline = median([item.metric_value for item in history]) if history else None
        if baseline is None:
            observation = "历史样本不足，暂不能判断相对表现"
            limitation = "缺少同账号、同平台、同指标的历史基线"
        else:
            direction = "高于" if current.metric_value > baseline else "低于或等于"
            observation = f"当前 {metric_name} {direction}历史中位数"
            limitation = "样本仅反映相关性，不能据此判断因果"
        return {
            "observation": observation,
            "current_value": current.metric_value,
            "baseline_median": baseline,
            "sample_size": len(history),
            "hypothesis": "内容开头与受众承诺的匹配度可能影响表现",
            "evidence_limit": limitation,
            "next_experiment": "保持主题不变，测试两种开头表达",
            "evidence_ids": [current.id, *[item.id for item in history]],
        }

    def create_strategy_memory(
        self,
        content: str,
        evidence_ids: list[str],
    ) -> StrategyMemoryCandidateModel:
        """兼容旧入口，但只创建不可注入的策略记忆候选。"""

        candidate_id = str(uuid4())
        candidate = StrategyMemoryCandidateModel(
            id=candidate_id,
            workspace_id=self.workspace_id,
            content=content,
            evidence_ids=evidence_ids,
            source_thread_id="manual-review",
            source_run_id=f"manual-{candidate_id}",
            extraction_reason="用户从复盘结果手动提出",
            merge_key=f"manual:{candidate_id}",
            status=MemoryCandidateStatus.PROPOSED.value,
        )
        self.session.add(candidate)
        self._audit("strategy_memory.proposed", "system", candidate.id, {})
        self.session.commit()
        return candidate

    def set_strategy_memory(
        self,
        memory_id: str,
        confirmed: bool,
    ) -> StrategyMemoryModel | StrategyMemoryCandidateModel:
        """由用户把候选提升为长期记忆，或拒绝、撤销已有记忆。"""

        memory = self.session.get(StrategyMemoryModel, memory_id)
        if memory is not None and memory.workspace_id == self.workspace_id:
            if confirmed:
                return memory
            memory.status = StrategyMemoryStatus.REVOKED.value
            memory.revoked = True
            memory.updated_at = utc_now()
            self._audit("strategy_memory.revoked", "demo-admin", memory.id, {})
            self.session.commit()
            return memory

        candidate = cast(
            StrategyMemoryCandidateModel,
            self._owned(StrategyMemoryCandidateModel, memory_id),
        )
        if candidate.status != MemoryCandidateStatus.PROPOSED.value:
            raise ValueError("策略记忆候选已经完成决策")
        now = utc_now()
        if candidate.expires_at is not None and candidate.expires_at <= now:
            candidate.status = MemoryCandidateStatus.EXPIRED.value
            candidate.resolved_at = now
            candidate.resolution_id = "ttl-expired"
            self.session.commit()
            raise ValueError("策略记忆候选已过期")
        if not confirmed:
            candidate.status = MemoryCandidateStatus.REJECTED.value
            candidate.resolved_at = now
            candidate.resolution_id = f"decision-{uuid4()}"
            self._audit("strategy_memory.rejected", "demo-admin", candidate.id, {})
            self.session.commit()
            return candidate

        memory = StrategyMemoryModel(
            id=candidate.id,
            workspace_id=self.workspace_id,
            content=candidate.content,
            evidence_ids=candidate.evidence_ids,
            source_candidate_ids=[candidate.id],
            merge_key=candidate.merge_key,
            status=StrategyMemoryStatus.ACTIVE.value,
            confirmed_by="demo-admin",
            confirmed_at=now,
            confirmed=True,
            revoked=False,
            created_at=now,
            updated_at=now,
        )
        self.session.add(memory)
        candidate.status = MemoryCandidateStatus.CONFIRMED.value
        candidate.resolved_at = now
        candidate.resolution_id = memory.id
        self._audit("strategy_memory.confirmed", "demo-admin", memory.id, {})
        self.session.commit()
        return memory

    def enqueue_memory_extraction(self, run_id: str, thread_id: str) -> None:
        """幂等写入后台记忆提取 Outbox，不在 API 请求内执行提取。"""

        if not run_id.strip() or not thread_id.strip():
            raise ValueError("run_id 和 thread_id 不能为空")
        existing = self.session.scalar(
            select(OutboxEventModel).where(
                OutboxEventModel.workspace_id == self.workspace_id,
                OutboxEventModel.event_type == "memory.extract",
                OutboxEventModel.aggregate_id == run_id,
            )
        )
        if existing is not None:
            return
        self.session.add(
            OutboxEventModel(
                id=str(uuid4()),
                workspace_id=self.workspace_id,
                event_type="memory.extract",
                aggregate_id=run_id,
                payload_json={"run_id": run_id, "thread_id": thread_id},
            )
        )
        self._audit("strategy_memory.extraction_queued", "system", run_id, {})
        self.session.commit()

    def get_or_create_connection(self, platform: str) -> PlatformConnectionModel:
        """获取平台连接；新连接只保存密钥槽位引用。"""

        connection = self.session.scalar(
            select(PlatformConnectionModel).where(
                PlatformConnectionModel.workspace_id == self.workspace_id,
                PlatformConnectionModel.platform == platform,
            )
        )
        if connection is None:
            connection = PlatformConnectionModel(
                id=str(uuid4()),
                workspace_id=self.workspace_id,
                platform=platform,
                credential_ref=f"env://{platform}",
            )
            self.session.add(connection)
            self.session.commit()
        return connection

    def replace_capabilities(
        self,
        connection: PlatformConnectionModel,
        snapshots: list[CapabilitySnapshot],
    ) -> list[ConnectionCapabilityModel]:
        """原子替换连接器能力快照，避免新旧状态混合。"""

        existing = list(
            self.session.scalars(
                select(ConnectionCapabilityModel).where(
                    ConnectionCapabilityModel.connection_id == connection.id
                )
            )
        )
        for item in existing:
            self.session.delete(item)
        models: list[ConnectionCapabilityModel] = []
        for snapshot in snapshots:
            model = ConnectionCapabilityModel(
                id=str(uuid4()),
                workspace_id=self.workspace_id,
                connection_id=connection.id,
                capability=snapshot.capability.value,
                support=snapshot.support.value,
                source=snapshot.source.value,
                verified_at=snapshot.verified_at,
                expires_at=snapshot.expires_at,
                required_scopes=list(snapshot.required_scopes),
                constraints_json=snapshot.constraints,
                reason_code=snapshot.reason_code,
            )
            self.session.add(model)
            models.append(model)
        connection.status = (
            "verified" if any(item.support == "verified" for item in models) else "conditional"
        )
        connection.verified_at = utc_now()
        connection.updated_at = utc_now()
        self._audit(
            "connection.capabilities.replaced",
            "demo-admin",
            connection.id,
            {"platform": connection.platform, "count": len(models)},
        )
        self.session.commit()
        return models

    def list_capabilities(self, platform: str) -> list[ConnectionCapabilityModel]:
        """返回当前工作空间指定平台的最新能力快照。"""

        connection = self.session.scalar(
            select(PlatformConnectionModel).where(
                PlatformConnectionModel.workspace_id == self.workspace_id,
                PlatformConnectionModel.platform == platform,
            )
        )
        if connection is None:
            return []
        return list(
            self.session.scalars(
                select(ConnectionCapabilityModel).where(
                    ConnectionCapabilityModel.workspace_id == self.workspace_id,
                    ConnectionCapabilityModel.connection_id == connection.id,
                )
            )
        )

    def is_capability_verified(self, platform: str, capability: str) -> bool:
        """检查指定能力是否存在、未过期且经过真实联调。"""

        item = self.session.scalar(
            select(ConnectionCapabilityModel)
            .join(
                PlatformConnectionModel,
                PlatformConnectionModel.id == ConnectionCapabilityModel.connection_id,
            )
            .where(
                ConnectionCapabilityModel.workspace_id == self.workspace_id,
                PlatformConnectionModel.platform == platform,
                ConnectionCapabilityModel.capability == capability,
                ConnectionCapabilityModel.support == "verified",
            )
        )
        if item is None:
            return False
        return item.expires_at is None or item.expires_at > utc_now()

    def claim_outbox_events(self, limit: int = 20) -> list[OutboxEventModel]:
        """读取尚未处理的 Outbox 事件供 Worker 消费。"""

        return list(
            self.session.scalars(
                select(OutboxEventModel)
                .where(OutboxEventModel.processed_at.is_(None))
                .order_by(OutboxEventModel.created_at)
                .limit(limit)
            )
        )

    def mark_outbox_processed(self, event: OutboxEventModel) -> None:
        """标记 Outbox 事件已完成，允许安全重放未完成事件。"""

        event.processed_at = utc_now()
        self.session.commit()

    def _owned(self, model_type: type[Any], object_id: str) -> Any:
        """读取对象并强制校验工作空间所有权。"""

        item = self.session.get(model_type, object_id)
        if item is None or item.workspace_id != self.workspace_id:
            raise LookupError("对象不存在")
        return item

    def _audit(
        self,
        event_type: str,
        actor_id: str,
        aggregate_id: str | None,
        payload: dict[str, Any],
    ) -> None:
        """把关键命令记录为不可由业务接口修改的审计事件。"""

        self.session.add(
            AuditEventModel(
                id=str(uuid4()),
                workspace_id=self.workspace_id,
                event_type=event_type,
                actor_id=actor_id,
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
