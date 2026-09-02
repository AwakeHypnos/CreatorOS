"""后台策略记忆提取、合并与过期编排测试。"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from creatoros.application.memory_lifecycle import (
    ExtractedMemoryCandidate,
    MemoryExpirationResult,
    MemoryExtractionInput,
    MemoryLifecycleService,
)
from creatoros.domain.memory import (
    MemoryCandidate,
    MemoryCandidateStatus,
    MemoryMergePlan,
)

NOW = datetime(2026, 9, 3, 5, 0, tzinfo=UTC)


class FixtureMemoryStore:
    """在内存中模拟候选持久化和原子合并。"""

    def __init__(self) -> None:
        """初始化候选映射和过期调用记录。"""

        self.candidates: dict[str, MemoryCandidate] = {}
        self.expiration_result = MemoryExpirationResult(0, 0)
        self.expire_calls: list[tuple[str, datetime]] = []

    def save_candidate(self, candidate: MemoryCandidate) -> MemoryCandidate:
        """按稳定 ID 幂等保存候选。"""

        existing = self.candidates.get(candidate.id)
        if existing is not None and existing != candidate:
            raise ValueError("相同候选 ID 的内容发生漂移")
        self.candidates[candidate.id] = candidate
        return candidate

    def list_pending_candidates(self, workspace_id: str) -> tuple[MemoryCandidate, ...]:
        """返回指定工作空间未决候选。"""

        return tuple(
            candidate
            for candidate in self.candidates.values()
            if candidate.workspace_id == workspace_id
            and candidate.status is MemoryCandidateStatus.PROPOSED
        )

    def apply_merge(
        self,
        plan: MemoryMergePlan,
        merged_candidate: MemoryCandidate,
        *,
        resolved_at: datetime,
    ) -> MemoryCandidate:
        """保存新候选并把来源候选标记为已合并。"""

        self.save_candidate(merged_candidate)
        for candidate_id in plan.candidate_ids:
            self.candidates[candidate_id] = replace(
                self.candidates[candidate_id],
                status=MemoryCandidateStatus.MERGED,
                resolved_at=resolved_at,
                resolution_id=merged_candidate.id,
            )
        return merged_candidate

    def expire(self, workspace_id: str, *, at: datetime) -> MemoryExpirationResult:
        """返回预设过期结果并记录调用。"""

        self.expire_calls.append((workspace_id, at))
        return self.expiration_result


class FixtureExtractor:
    """返回测试指定的结构化候选。"""

    def __init__(self, candidates: tuple[ExtractedMemoryCandidate, ...]) -> None:
        """保存固定提取结果。"""

        self.candidates = candidates
        self.calls = 0

    async def extract(
        self,
        extraction_input: MemoryExtractionInput,
    ) -> tuple[ExtractedMemoryCandidate, ...]:
        """记录调用并返回固定候选。"""

        self.calls += 1
        return self.candidates


class FixtureMerger:
    """把同键候选按 ID 顺序合并为固定文本。"""

    def __init__(self, *, omit_last: bool = False) -> None:
        """可选模拟合并计划漏掉来源候选。"""

        self.omit_last = omit_last
        self.calls = 0

    async def plan_merge(
        self,
        merge_key: str,
        candidates: tuple[MemoryCandidate, ...],
    ) -> MemoryMergePlan:
        """生成保留证据并覆盖候选的合并计划。"""

        self.calls += 1
        candidate_ids = tuple(item.id for item in candidates)
        if self.omit_last:
            candidate_ids = candidate_ids[:-1]
        evidence_ids = tuple(
            dict.fromkeys(
                evidence for candidate in candidates for evidence in candidate.evidence_ids
            )
        )
        return MemoryMergePlan(
            merge_key=merge_key,
            candidate_ids=candidate_ids,
            merged_content="两次复盘都建议验证知识类内容的晚间发布窗口。",
            evidence_ids=evidence_ids,
            rationale="同一策略维度的多次复盘需要合并后再确认",
        )


def _extraction_input(run_id: str = "run-1") -> MemoryExtractionInput:
    """创建受限线程提取输入。"""

    return MemoryExtractionInput(
        workspace_id="workspace-a",
        source_thread_id=f"thread-{run_id}",
        source_run_id=run_id,
        conclusions=("建议验证晚间发布窗口",),
        evidence_ids=("metric-1", "content-1"),
        extracted_at=NOW,
    )


def _extracted() -> ExtractedMemoryCandidate:
    """创建单条结构化提取结果。"""

    return ExtractedMemoryCandidate(
        content="知识类内容在晚间发布可能更适合当前账号。",
        evidence_ids=("metric-1",),
        extraction_reason="线程复盘提出下一轮时间窗口实验",
        merge_key="publishing-time:knowledge",
    )


@pytest.mark.asyncio
async def test_extraction_only_saves_idempotent_unconfirmed_candidate() -> None:
    """同一 Run 重放提取必须复用候选 ID，且候选保持 proposed。"""

    store = FixtureMemoryStore()
    extractor = FixtureExtractor((_extracted(),))
    service = MemoryLifecycleService(store, extractor, FixtureMerger())

    first = await service.extract_candidates(_extraction_input())
    replay = await service.extract_candidates(_extraction_input())

    assert first == replay
    assert len(store.candidates) == 1
    assert first[0].status is MemoryCandidateStatus.PROPOSED
    assert first[0].source_run_id == "run-1"
    assert first[0].expires_at == NOW + timedelta(days=14)


@pytest.mark.asyncio
async def test_extraction_rejects_evidence_outside_thread_snapshot() -> None:
    """提取器不得伪造线程输入之外的证据引用。"""

    invalid = replace(_extracted(), evidence_ids=("foreign-evidence",))
    service = MemoryLifecycleService(
        FixtureMemoryStore(),
        FixtureExtractor((invalid,)),
        FixtureMerger(),
    )

    with pytest.raises(ValueError, match="线程输入之外"):
        await service.extract_candidates(_extraction_input())


@pytest.mark.asyncio
async def test_merge_resolves_sources_but_keeps_result_unconfirmed() -> None:
    """多线程同键候选合并后仍必须停留在 proposed 等待人工确认。"""

    store = FixtureMemoryStore()
    service = MemoryLifecycleService(
        store,
        FixtureExtractor((_extracted(),)),
        FixtureMerger(),
    )
    first = (await service.extract_candidates(_extraction_input("run-1")))[0]
    second = (await service.extract_candidates(_extraction_input("run-2")))[0]

    merged = await service.merge_pending("workspace-a", merged_at=NOW + timedelta(hours=1))

    assert len(merged) == 1
    assert merged[0].status is MemoryCandidateStatus.PROPOSED
    assert set(merged[0].evidence_ids) == {"metric-1"}
    assert store.candidates[first.id].status is MemoryCandidateStatus.MERGED
    assert store.candidates[second.id].resolution_id == merged[0].id


@pytest.mark.asyncio
async def test_merge_rejects_plan_that_drops_source_candidate() -> None:
    """合并计划遗漏任一来源候选时不得修改持久化状态。"""

    store = FixtureMemoryStore()
    service = MemoryLifecycleService(
        store,
        FixtureExtractor((_extracted(),)),
        FixtureMerger(omit_last=True),
    )
    await service.extract_candidates(_extraction_input("run-1"))
    await service.extract_candidates(_extraction_input("run-2"))
    await service.extract_candidates(_extraction_input("run-3"))

    with pytest.raises(ValueError, match="完整覆盖"):
        await service.merge_pending("workspace-a", merged_at=NOW + timedelta(hours=1))

    assert all(item.status is MemoryCandidateStatus.PROPOSED for item in store.candidates.values())


def test_expiration_delegates_without_calling_model_ports() -> None:
    """TTL 清理必须是确定性存储操作，不触发提取或合并模型。"""

    store = FixtureMemoryStore()
    store.expiration_result = MemoryExpirationResult(2, 1)
    extractor = FixtureExtractor(())
    merger = FixtureMerger()
    service = MemoryLifecycleService(store, extractor, merger)

    result = service.expire("workspace-a", at=NOW)

    assert result == MemoryExpirationResult(2, 1)
    assert store.expire_calls == [("workspace-a", NOW)]
    assert extractor.calls == 0
    assert merger.calls == 0
