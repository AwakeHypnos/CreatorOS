"""按上下文缺口触发的 JIT retrieval 应用协议。"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from creatoros.application.context_retrieval import (
    ContextSelection,
    HybridSearchRequest,
    RetrievedContext,
)
from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPolicy,
    ContextSourceKind,
)
from creatoros.domain.models import utc_now


class ContextRetriever(Protocol):
    """声明 JIT 编排可调用的上下文检索能力。"""

    async def retrieve(
        self,
        request: HybridSearchRequest,
        policy: ContextPolicy,
    ) -> ContextSelection:
        """执行一次受策略约束的上下文检索。"""

        ...


@dataclass(frozen=True, slots=True)
class JITRetrievalRequest:
    """描述 Agent 在步骤边界声明的具体上下文缺口。"""

    workspace_id: str
    query_text: str
    reason: str
    required_source_kinds: tuple[ContextSourceKind, ...] = ()
    limit: int = 8
    candidate_pool: int = 40
    force: bool = False
    retrieved_at: datetime | None = None

    def __post_init__(self) -> None:
        """拒绝无租户、无查询、无原因或重复来源声明。"""

        if not self.workspace_id.strip():
            raise ValueError("workspace_id 不能为空")
        if not self.query_text.strip():
            raise ValueError("query_text 不能为空")
        if not self.reason.strip():
            raise ValueError("reason 不能为空")
        if self.limit <= 0:
            raise ValueError("limit 必须大于 0")
        if self.candidate_pool < self.limit:
            raise ValueError("candidate_pool 不能小于 limit")
        if len(set(self.required_source_kinds)) != len(self.required_source_kinds):
            raise ValueError("required_source_kinds 不能重复")
        if self.retrieved_at is not None:
            _require_timezone("retrieved_at", self.retrieved_at)

    def observation_time(self) -> datetime:
        """返回本次缺口判断使用的带时区时间。"""

        return self.retrieved_at or utc_now()


@dataclass(frozen=True, slots=True)
class JITRetrievalResult:
    """记录是否触发检索、复用项和仍缺失的来源类别。"""

    triggered: bool
    reason: str
    reused_item_ids: tuple[str, ...]
    missing_source_kinds: tuple[ContextSourceKind, ...]
    selection: ContextSelection | None = None


class JITRetrievalService:
    """只在声明的上下文缺口尚未满足时执行即时检索。"""

    def __init__(self, retriever: ContextRetriever) -> None:
        """注入受控混合检索服务。"""

        self.retriever = retriever

    async def retrieve_if_needed(
        self,
        request: JITRetrievalRequest,
        existing_items: Sequence[ContextItem],
        policy: ContextPolicy,
    ) -> JITRetrievalResult:
        """复用有效上下文，或按缺口执行一次受预算约束的检索。"""

        at = request.observation_time()
        reusable = self._reusable_items(
            request.workspace_id,
            existing_items,
            policy,
            at=at,
        )
        available_kinds = {item.source.kind for item in reusable}
        required_kinds = set(request.required_source_kinds)
        missing_before = required_kinds - available_kinds
        if not request.force and required_kinds and not missing_before:
            return JITRetrievalResult(
                triggered=False,
                reason=request.reason,
                reused_item_ids=tuple(item.id for item in reusable),
                missing_source_kinds=(),
            )
        selection = await self.retriever.retrieve(
            HybridSearchRequest(
                workspace_id=request.workspace_id,
                query_text=request.query_text,
                limit=request.limit,
                candidate_pool=request.candidate_pool,
                retrieved_at=at,
            ),
            policy,
        )
        jit_items = tuple(self._mark_jit(candidate) for candidate in selection.items)
        jit_selection = replace(selection, items=jit_items)
        retrieved_kinds = {candidate.item.source.kind for candidate in jit_items}
        missing_after = required_kinds - available_kinds - retrieved_kinds
        return JITRetrievalResult(
            triggered=True,
            reason=request.reason,
            reused_item_ids=tuple(item.id for item in reusable),
            missing_source_kinds=tuple(sorted(missing_after, key=lambda item: item.value)),
            selection=jit_selection,
        )

    @staticmethod
    def _reusable_items(
        workspace_id: str,
        items: Sequence[ContextItem],
        policy: ContextPolicy,
        *,
        at: datetime,
    ) -> tuple[ContextItem, ...]:
        """筛出同租户且仍满足策略的现有上下文。"""

        reusable: list[ContextItem] = []
        for item in items:
            if item.workspace_id != workspace_id:
                raise ValueError("现有上下文包含其他工作空间数据")
            if policy.accepts(item, at=at):
                reusable.append(item)
        return tuple(reusable)

    @staticmethod
    def _mark_jit(candidate: RetrievedContext) -> RetrievedContext:
        """把即时检索结果统一标记为 JIT_RETRIEVAL。"""

        return replace(
            candidate,
            item=replace(
                candidate.item,
                injection_reason=ContextInjectionReason.JIT_RETRIEVAL,
            ),
        )


def _require_timezone(name: str, value: datetime) -> None:
    """要求 JIT 缺口判断时间包含时区。"""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须包含时区")
