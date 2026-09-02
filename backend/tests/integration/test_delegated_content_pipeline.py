"""研究、创作、审核受控子 Agent 管线集成测试。"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from creatoros.application.agent_delegation import TaskDelegationService
from creatoros.application.delegated_content_pipeline import (
    DelegatedContentPipeline,
    default_delegated_executors,
    default_delegation_policies,
)
from creatoros.domain.agent_delegation import (
    DelegationContextRef,
    DelegationInputKind,
)
from creatoros.domain.models import utc_now
from creatoros.infrastructure.agent_delegation import (
    SQLAlchemyDelegationContextResolver,
    SQLAlchemyDelegationStore,
)
from creatoros.infrastructure.database import (
    AgentDelegationResultModel,
    AgentDelegationTaskModel,
)
from creatoros.infrastructure.repository import SQLAlchemyRepository


@pytest.mark.asyncio
async def test_pipeline_chains_three_roles_without_parent_context_sharing(
    session_factory,
) -> None:
    """创作只读研究结果、审核只读创作结果，三项任务均独立持久化。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        evidence = repository.add_evidence(
            {
                "title": "受控委托",
                "content": "研究、创作、审核应通过结构化结果引用串联。",
                "source_type": "fixture",
                "source_id": "fixture://delegated-pipeline",
                "observed_at": datetime.now(UTC),
                "confidence": "high",
            }
        )
        delegation_service = TaskDelegationService(
            SQLAlchemyDelegationStore(session, "workspace-a"),
            SQLAlchemyDelegationContextResolver(session, "workspace-a"),
            default_delegated_executors(),
        )
        pipeline = DelegatedContentPipeline(
            delegation_service,
            default_delegation_policies(),
        )
        evidence_ref = DelegationContextRef(
            id="pipeline-evidence-ref",
            kind=DelegationInputKind.EVIDENCE,
            source_id=evidence.id,
            token_count=len(evidence.content),
            injection_reason="研究任务核验用户导入证据",
        )
        delegated_at = utc_now()

        first = await pipeline.run(
            workspace_id="workspace-a",
            parent_run_id="parent-run-pipeline",
            parent_step_id="delegate_content_agents",
            evidence_refs=(evidence_ref,),
            delegated_at=delegated_at,
        )
        replay = await pipeline.run(
            workspace_id="workspace-a",
            parent_run_id="parent-run-pipeline",
            parent_step_id="delegate_content_agents",
            evidence_refs=(evidence_ref,),
            delegated_at=delegated_at,
        )

        assert replay == first
        assert first.review.output_data["verdict"] == "approved"
        assert first.review.output_data["draft"] == first.creation.output_data["draft"]
        assert first.research.evidence_ids == (evidence.id,)
        tasks = list(
            session.scalars(
                select(AgentDelegationTaskModel).order_by(
                    AgentDelegationTaskModel.created_at,
                    AgentDelegationTaskModel.role,
                )
            )
        )
        task_by_role = {task.role: task for task in tasks}
        assert len(tasks) == 3
        assert task_by_role["researcher"].input_refs_json[0]["kind"] == "evidence"
        assert task_by_role["creator"].input_refs_json == [
            {
                "id": f"result-ref:{first.research.task_id}",
                "kind": "delegation_result",
                "source_id": first.research.task_id,
                "token_count": first.research.usage.output_tokens,
                "injection_reason": "创作任务消费研究结果",
            }
        ]
        assert task_by_role["reviewer"].input_refs_json[0]["source_id"] == first.creation.task_id
        assert session.scalar(select(func.count()).select_from(AgentDelegationResultModel)) == 3


@pytest.mark.asyncio
async def test_pipeline_rejects_empty_research_scope_before_delegation(
    session_factory,
) -> None:
    """没有显式 Evidence/Context 引用时不得创建任何子 Agent 任务。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        pipeline = DelegatedContentPipeline(
            TaskDelegationService(
                SQLAlchemyDelegationStore(session, "workspace-a"),
                SQLAlchemyDelegationContextResolver(session, "workspace-a"),
                default_delegated_executors(),
            ),
            default_delegation_policies(),
        )

        with pytest.raises(ValueError, match="必须包含"):
            await pipeline.run(
                workspace_id="workspace-a",
                parent_run_id="parent-run-empty",
                parent_step_id="delegate_content_agents",
                evidence_refs=(),
            )

        assert session.scalar(select(func.count()).select_from(AgentDelegationTaskModel)) == 0
