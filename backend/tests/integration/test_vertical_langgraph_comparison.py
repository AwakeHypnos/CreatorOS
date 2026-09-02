"""纵向 MVP 在自研 Runtime 与 LangGraph 上的契约对照测试。"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

pytest.importorskip("langgraph", reason="需要 comparison 依赖组")

from creatoros.application.agent_runtime import AgentWorkflow, StepPolicy
from creatoros.application.vertical_mvp_workflow import (
    GenerateContentStep,
    PersistContentStep,
    ScoreNichesStep,
    SelectContextStep,
    VerticalMVPAgentService,
)
from creatoros.infrastructure.agent_runtime_repository import SQLAlchemyAgentRuntimeStore
from creatoros.infrastructure.database import ContentItemModel
from creatoros.infrastructure.langgraph_comparison import LangGraphComparisonRuntime
from creatoros.infrastructure.llm import FixtureLLMAdapter
from creatoros.infrastructure.repository import SQLAlchemyRepository


def _comparison_workflow(
    repository: SQLAlchemyRepository,
    llm: FixtureLLMAdapter,
) -> AgentWorkflow:
    """用同一批应用步骤构造独立 LangGraph 对照图。"""

    timeout_seconds = VerticalMVPAgentService.model_timeout_seconds
    return AgentWorkflow(
        name=VerticalMVPAgentService.workflow_name,
        version=VerticalMVPAgentService.workflow_version,
        start_step=ScoreNichesStep.name,
        steps={
            ScoreNichesStep.name: ScoreNichesStep(),
            SelectContextStep.name: SelectContextStep(),
            GenerateContentStep.name: GenerateContentStep(llm, timeout_seconds),
            PersistContentStep.name: PersistContentStep(repository),
        },
        step_policies={
            GenerateContentStep.name: StepPolicy(
                timeout_seconds=timeout_seconds,
                max_attempts=2,
            )
        },
    )


@pytest.mark.asyncio
async def test_vertical_mvp_matches_across_custom_and_langgraph_runtimes(
    session_factory,
) -> None:
    """两种 Runtime 必须产生相同领域结果，并复用幂等内容副作用。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        repository.save_profile(
            {
                "goals": "验证编排层可替换",
                "skills": ["Python"],
                "resources": ["Runtime Trace"],
                "audience": "工程师",
                "weekly_hours": 6,
            }
        )
        repository.add_evidence(
            {
                "title": "Runtime 对照",
                "content": "自研 Runtime 与 LangGraph 必须消费相同领域步骤。",
                "source_type": "fixture",
                "source_id": "fixture://runtime-comparison",
                "observed_at": datetime.now(UTC),
                "confidence": "high",
            }
        )
        llm = FixtureLLMAdapter()
        store = SQLAlchemyAgentRuntimeStore(session, repository.workspace_id)
        custom_runtime = VerticalMVPAgentService(repository, llm, store)

        custom_output = await custom_runtime.run(idempotency_key="runtime-comparison")
        custom_state = store.load_state(custom_output["run_id"])

        langgraph_runtime = LangGraphComparisonRuntime(_comparison_workflow(repository, llm))
        initial = langgraph_runtime.create(
            thread_id=f"comparison:{custom_state.thread_id}",
            run_id=custom_state.run_id,
            input_data=custom_state.input_data,
            budget=custom_state.budget,
        )
        compared = await langgraph_runtime.run(initial)

        assert compared.state.status == custom_state.status
        assert compared.state.checkpoint_version == custom_state.checkpoint_version == 4
        assert compared.state.output_data == custom_state.output_data
        assert compared.completed_steps == (
            ScoreNichesStep.name,
            SelectContextStep.name,
            GenerateContentStep.name,
            PersistContentStep.name,
        )
        assert [tool.tool_name for tool in compared.tool_calls] == [
            "context.jit_retrieve",
            "llm.generate_content",
        ]
        assert [artifact.name for artifact in compared.artifacts] == ["vertical-mvp-content"]
        assert session.scalar(select(func.count()).select_from(ContentItemModel)) == 1
