"""后台记忆确定性提取器与精确合并器测试。"""

from datetime import UTC, datetime, timedelta

import pytest

from creatoros.application.memory_lifecycle import MemoryExtractionInput
from creatoros.domain.memory import MemoryCandidate
from creatoros.infrastructure.memory_processors import (
    DeterministicMemoryExtractor,
    ExactMemoryMerger,
)

NOW = datetime(2026, 9, 3, 7, 0, tzinfo=UTC)


def _candidate(candidate_id: str, content: str, evidence_id: str) -> MemoryCandidate:
    """创建精确合并候选。"""

    return MemoryCandidate(
        id=candidate_id,
        workspace_id="workspace-a",
        content=content,
        evidence_ids=(evidence_id,),
        source_thread_id=f"thread-{candidate_id}",
        source_run_id=f"run-{candidate_id}",
        extraction_reason="确定性提取",
        merge_key="confirmed-action:same",
        proposed_at=NOW,
        expires_at=NOW + timedelta(days=14),
    )


@pytest.mark.asyncio
async def test_extractor_deduplicates_normalized_confirmed_actions() -> None:
    """大小写和空白差异不应生成重复候选。"""

    extraction_input = MemoryExtractionInput(
        workspace_id="workspace-a",
        source_thread_id="thread-1",
        source_run_id="run-1",
        conclusions=("Test Evening Window", "  test   evening window  "),
        evidence_ids=("metric-1",),
        extracted_at=NOW,
    )

    result = await DeterministicMemoryExtractor().extract(extraction_input)

    assert len(result) == 1
    assert result[0].content == "Test Evening Window"
    assert result[0].merge_key.startswith("confirmed-action:")


@pytest.mark.asyncio
async def test_exact_merger_preserves_all_evidence_without_new_content() -> None:
    """规范化内容相同时应保留稳定代表文本和全部证据。"""

    first = _candidate("candidate-a", "Test Evening Window", "metric-1")
    second = _candidate("candidate-b", " test   evening window ", "metric-2")

    plan = await ExactMemoryMerger().plan_merge(first.merge_key, (second, first))

    assert plan.merged_content == first.content
    assert plan.evidence_ids == ("metric-2", "metric-1")
    assert set(plan.candidate_ids) == {first.id, second.id}


@pytest.mark.asyncio
async def test_exact_merger_rejects_semantic_guessing() -> None:
    """内容并非精确等价时，后台不得自行综合为新策略。"""

    first = _candidate("candidate-a", "晚间发布", "metric-1")
    second = _candidate("candidate-b", "中午发布", "metric-2")

    with pytest.raises(ValueError, match="规范化内容相同"):
        await ExactMemoryMerger().plan_merge(first.merge_key, (first, second))
