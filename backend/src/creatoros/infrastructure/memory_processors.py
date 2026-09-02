"""后台记忆任务使用的确定性最小提取器与精确合并器。"""

import hashlib
import re
from collections.abc import Sequence

from creatoros.application.memory_lifecycle import (
    ExtractedMemoryCandidate,
    MemoryExtractionInput,
)
from creatoros.domain.memory import MemoryCandidate, MemoryMergePlan


class DeterministicMemoryExtractor:
    """只把工作流明确输出的建议转换为待确认候选。"""

    async def extract(
        self,
        extraction_input: MemoryExtractionInput,
    ) -> tuple[ExtractedMemoryCandidate, ...]:
        """按规范化结论生成稳定 merge_key，不推断输入之外的新结论。"""

        extracted: list[ExtractedMemoryCandidate] = []
        seen_keys: set[str] = set()
        for conclusion in extraction_input.conclusions:
            normalized = _normalize(conclusion)
            merge_key = f"confirmed-action:{hashlib.sha256(normalized.encode()).hexdigest()}"
            if merge_key in seen_keys:
                continue
            seen_keys.add(merge_key)
            extracted.append(
                ExtractedMemoryCandidate(
                    content=conclusion.strip(),
                    evidence_ids=extraction_input.evidence_ids,
                    extraction_reason="从已完成工作流的明确建议中确定性提取",
                    merge_key=merge_key,
                )
            )
        return tuple(extracted)


class ExactMemoryMerger:
    """只合并规范化内容相同的候选，避免后台擅自综合新策略。"""

    async def plan_merge(
        self,
        merge_key: str,
        candidates: Sequence[MemoryCandidate],
    ) -> MemoryMergePlan:
        """保留稳定代表文本并合并去重后的全部证据引用。"""

        if len(candidates) < 2:
            raise ValueError("精确合并至少需要两个候选")
        if any(candidate.merge_key != merge_key for candidate in candidates):
            raise ValueError("候选 merge_key 不一致")
        normalized_contents = {_normalize(candidate.content) for candidate in candidates}
        if len(normalized_contents) != 1:
            raise ValueError("确定性合并只支持规范化内容相同的候选")
        representative = min(candidates, key=lambda item: item.id)
        evidence_ids = tuple(
            dict.fromkeys(
                evidence_id for candidate in candidates for evidence_id in candidate.evidence_ids
            )
        )
        return MemoryMergePlan(
            merge_key=merge_key,
            candidate_ids=tuple(candidate.id for candidate in candidates),
            merged_content=representative.content,
            evidence_ids=evidence_ids,
            rationale="规范化内容相同，合并重复候选并保留全部证据",
        )


def _normalize(value: str) -> str:
    """统一大小写和空白，形成精确合并使用的稳定文本。"""

    return re.sub(r"\s+", " ", value.strip().lower())
