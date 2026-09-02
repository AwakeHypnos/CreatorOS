"""上下文压缩端口与确定性预算编排。"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPolicy,
    ContextPriority,
)


class ContextCompactionPort(Protocol):
    """隔离具体模型或提取式上下文压缩实现。"""

    async def compact(
        self,
        *,
        workspace_id: str,
        items: Sequence[ContextItem],
        max_tokens: int,
        at: datetime,
    ) -> ContextItem:
        """把多条可压缩上下文合并为一条可审计摘要。"""

        ...


@dataclass(frozen=True, slots=True)
class ContextCompactionResult:
    """记录压缩前后 Token、保留项和被替换项。"""

    items: tuple[ContextItem, ...]
    original_tokens: int
    compacted_tokens: int
    removed_item_ids: tuple[str, ...]
    compacted: bool


class ContextCompactionService:
    """在硬预算和不可压缩优先级边界内执行上下文压缩。"""

    def __init__(self, compaction_port: ContextCompactionPort) -> None:
        """注入可替换压缩端口。"""

        self.compaction_port = compaction_port

    async def compact(
        self,
        items: Sequence[ContextItem],
        policy: ContextPolicy,
        *,
        at: datetime,
    ) -> ContextCompactionResult:
        """过滤失效项，并在策略阈值达到时压缩非 REQUIRED 上下文。"""

        eligible, filtered_ids = self._eligible_items(items, policy, at=at)
        original_tokens = sum(item.token_count for item in eligible)
        needs_compaction = (
            len(eligible) > policy.max_items
            or original_tokens > policy.max_total_tokens
            or policy.should_compact(original_tokens)
        )
        if not needs_compaction:
            return ContextCompactionResult(
                items=eligible,
                original_tokens=original_tokens,
                compacted_tokens=original_tokens,
                removed_item_ids=filtered_ids,
                compacted=False,
            )
        required = tuple(item for item in eligible if item.priority is ContextPriority.REQUIRED)
        compressible = tuple(
            item for item in eligible if item.priority is not ContextPriority.REQUIRED
        )
        required_tokens = sum(item.token_count for item in required)
        if required_tokens > policy.max_total_tokens or len(required) > policy.max_items:
            raise ValueError("REQUIRED 上下文已超过硬预算，禁止静默裁剪")
        if not compressible:
            return ContextCompactionResult(
                items=required,
                original_tokens=original_tokens,
                compacted_tokens=required_tokens,
                removed_item_ids=filtered_ids,
                compacted=False,
            )
        if len(required) + 1 > policy.max_items:
            raise ValueError("REQUIRED 上下文未给压缩摘要保留条目空间")
        summary_budget = min(
            policy.max_item_tokens,
            policy.max_total_tokens - required_tokens,
        )
        if summary_budget <= 0:
            raise ValueError("REQUIRED 上下文未给压缩摘要保留 Token 预算")
        workspace_id = self._workspace_id(eligible)
        summary = await self.compaction_port.compact(
            workspace_id=workspace_id,
            items=compressible,
            max_tokens=summary_budget,
            at=at,
        )
        self._validate_summary(
            summary,
            workspace_id=workspace_id,
            max_tokens=summary_budget,
            policy=policy,
            at=at,
        )
        final_items = (*required, summary)
        compacted_tokens = sum(item.token_count for item in final_items)
        return ContextCompactionResult(
            items=final_items,
            original_tokens=original_tokens,
            compacted_tokens=compacted_tokens,
            removed_item_ids=(
                *filtered_ids,
                *(item.id for item in compressible),
            ),
            compacted=True,
        )

    @staticmethod
    def _eligible_items(
        items: Sequence[ContextItem],
        policy: ContextPolicy,
        *,
        at: datetime,
    ) -> tuple[tuple[ContextItem, ...], tuple[str, ...]]:
        """去重并过滤不满足 TTL、优先级和单项 Token 的上下文。"""

        eligible: list[ContextItem] = []
        removed_ids: list[str] = []
        seen_ids: set[str] = set()
        for item in items:
            if item.id in seen_ids or not policy.accepts(item, at=at):
                removed_ids.append(item.id)
                continue
            seen_ids.add(item.id)
            eligible.append(item)
        return tuple(eligible), tuple(removed_ids)

    @staticmethod
    def _workspace_id(items: Sequence[ContextItem]) -> str:
        """要求一次压缩只处理单一工作空间。"""

        workspace_ids = {item.workspace_id for item in items}
        if len(workspace_ids) != 1:
            raise ValueError("一次上下文压缩不能跨越多个工作空间")
        return next(iter(workspace_ids))

    @staticmethod
    def _validate_summary(
        summary: ContextItem,
        *,
        workspace_id: str,
        max_tokens: int,
        policy: ContextPolicy,
        at: datetime,
    ) -> None:
        """再次校验模型或提取器返回的压缩摘要。"""

        if summary.workspace_id != workspace_id:
            raise ValueError("压缩摘要返回了其他工作空间")
        if summary.injection_reason is not ContextInjectionReason.COMPACTION_SUMMARY:
            raise ValueError("压缩摘要必须标记 COMPACTION_SUMMARY 注入原因")
        if summary.token_count > max_tokens:
            raise ValueError("压缩摘要超过分配的 Token 预算")
        if not policy.accepts(summary, at=at):
            raise ValueError("压缩摘要不满足 ContextPolicy")
