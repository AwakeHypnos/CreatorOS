"""纵向 MVP JIT 上下文步骤测试。"""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from creatoros.application.context_retrieval import (
    ContextSelection,
    HybridSearchRequest,
    RetrievedContext,
)
from creatoros.application.vertical_mvp_workflow import SelectContextStep
from creatoros.domain.agent_runtime import AgentState
from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPolicy,
    ContextPriority,
    ContextSource,
    ContextSourceKind,
)


class FixtureContextRetriever:
    """返回固定候选并保存工作流发出的检索请求。"""

    def __init__(self, items: tuple[ContextItem, ...]) -> None:
        """保存预设上下文。"""

        self.items = items
        self.requests: list[HybridSearchRequest] = []

    async def retrieve(
        self,
        request: HybridSearchRequest,
        policy: ContextPolicy,
    ) -> ContextSelection:
        """把固定上下文包装为外部混合检索结果。"""

        self.requests.append(request)
        candidates = tuple(
            RetrievedContext(item=item, score=0.1 / rank, semantic_rank=rank)
            for rank, item in enumerate(self.items, start=1)
        )
        return ContextSelection(
            items=candidates,
            total_tokens=sum(item.token_count for item in self.items),
            omitted_candidates=0,
            embedding_provider="fixture-vector",
            embedding_model="fixture-vector-v1",
            embedding_dimensions=1536,
        )


def _state() -> AgentState:
    """创建已完成赛道评分的工作流 checkpoint。"""

    return AgentState(
        run_id="run-context",
        thread_id="thread-context",
        workflow_name="vertical-mvp",
        workflow_version="3",
        next_step="select_context",
        checkpoint_version=1,
        input_data={
            "workspace_id": "workspace-a",
            "profile": {
                "goals": "验证检索注入",
                "skills": ["Python"],
                "resources": ["日志"],
                "audience": "工程师",
                "weekly_hours": 5,
            },
            "evidence": [
                {
                    "id": "frozen-evidence",
                    "title": "冻结输入",
                    "content": "不应覆盖注入检索结果。",
                    "source_type": "fixture",
                    "source_id": "fixture://frozen",
                    "observed_at": "2026-09-03T01:00:00+00:00",
                    "confidence": "high",
                }
            ],
        },
        state_data={"niche_candidates": [{"name": "AI 应用工程"}]},
    )


def _context_item(kind: ContextSourceKind = ContextSourceKind.EVIDENCE) -> ContextItem:
    """创建由注入检索器返回的上下文项。"""

    observed_at = datetime(2026, 9, 3, 1, 0, tzinfo=UTC)
    return ContextItem(
        id="retrieved-evidence",
        workspace_id="workspace-a",
        content="检索结果必须进入模型上下文。",
        token_count=18,
        source=ContextSource(
            kind=kind,
            source_id="fixture://retrieved",
            observed_at=observed_at,
        ),
        priority=ContextPriority.HIGH,
        ttl_seconds=3600,
        injection_reason=ContextInjectionReason.HYBRID_RETRIEVAL,
        retrieved_at=observed_at,
        metadata={
            "title": "注入检索结果",
            "source_type": "fixture",
            "confidence": "high",
        },
    )


@pytest.mark.asyncio
async def test_step_uses_injected_retriever_and_records_context_trace() -> None:
    """注入检索器的结果必须替代冻结输入并保留 JIT 审计字段。"""

    retriever = FixtureContextRetriever((_context_item(),))

    result = await SelectContextStep(retriever).run(_state())

    selected = result.state_updates["selected_context"]
    trace = result.state_updates["context_trace"]
    assert isinstance(selected, list)
    assert selected[0]["id"] == "retrieved-evidence"
    assert isinstance(trace, list)
    assert trace[0]["injection_reason"] == "jit_retrieval"
    assert retriever.requests[0].workspace_id == "workspace-a"
    assert "AI 应用工程" in retriever.requests[0].query_text
    assert result.tool_calls[0].result["embedding_dimensions"] == 1536


@pytest.mark.asyncio
async def test_step_fails_when_retrieval_does_not_fill_evidence_gap() -> None:
    """检索只返回其他来源时不得继续调用内容生成。"""

    retriever = FixtureContextRetriever((_context_item(ContextSourceKind.CONTENT),))

    with pytest.raises(ValueError, match="上下文缺口未满足：evidence"):
        await SelectContextStep(retriever).run(_state())


@pytest.mark.asyncio
async def test_step_uses_service_workspace_for_pre_upgrade_checkpoint() -> None:
    """升级前未冻结 workspace_id 的 checkpoint 应使用服务端租户恢复。"""

    state = _state()
    legacy_state = replace(
        state,
        input_data={key: value for key, value in state.input_data.items() if key != "workspace_id"},
    )

    result = await SelectContextStep(workspace_id="workspace-a").run(legacy_state)

    selected = result.state_updates["selected_context"]
    assert isinstance(selected, list)
    assert selected[0]["id"] == "frozen-evidence"
