"""混合检索离线评测的领域无关指标计算。"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from creatoros.application.context_retrieval import (
    ContextSelection,
    HybridSearchRequest,
    RetrievedContext,
)
from creatoros.domain.agent_runtime import JsonValue
from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPolicy,
    ContextPriority,
    ContextSource,
    ContextSourceKind,
)


@dataclass(frozen=True, slots=True)
class RetrievalEvalCase:
    """描述一条带租户、相关项和新鲜度要求的检索用例。"""

    id: str
    workspace_id: str
    query_text: str
    relevant_item_ids: tuple[str, ...]
    top_k: int
    observed_at: datetime
    expected_no_results: bool = False
    max_relevant_age_seconds: int | None = None
    required_source_kinds: tuple[ContextSourceKind, ...] = ()
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """拒绝无法计算指标或含糊表达预期的评测用例。"""

        for name, value in (
            ("id", self.id),
            ("workspace_id", self.workspace_id),
            ("query_text", self.query_text),
        ):
            if not value.strip():
                raise ValueError(f"{name} 不能为空")
        if self.top_k <= 0:
            raise ValueError("top_k 必须大于 0")
        _require_timezone("observed_at", self.observed_at)
        if len(set(self.relevant_item_ids)) != len(self.relevant_item_ids):
            raise ValueError("relevant_item_ids 不能重复")
        if self.expected_no_results == bool(self.relevant_item_ids):
            raise ValueError("无结果预期和相关项声明不一致")
        if self.max_relevant_age_seconds is not None:
            if self.max_relevant_age_seconds <= 0:
                raise ValueError("max_relevant_age_seconds 必须大于 0")
            if self.expected_no_results:
                raise ValueError("无结果用例不能声明相关证据新鲜度")
        if len(set(self.required_source_kinds)) != len(self.required_source_kinds):
            raise ValueError("required_source_kinds 不能重复")
        if len(set(self.tags)) != len(self.tags):
            raise ValueError("tags 不能重复")


@dataclass(frozen=True, slots=True)
class RetrievalEvalDocument:
    """描述评测时可被索引的固定语料文档。"""

    id: str
    workspace_id: str
    content: str
    token_count: int
    source_kind: ContextSourceKind
    source_id: str
    observed_at: datetime
    priority: ContextPriority = ContextPriority.NORMAL
    ttl_seconds: int | None = None
    locator: str | None = None
    version: str | None = None
    metadata: dict[str, JsonValue] | None = None

    def __post_init__(self) -> None:
        """拒绝无法追踪、无法分词或时间含糊的评测文档。"""

        for name, value in (
            ("id", self.id),
            ("workspace_id", self.workspace_id),
            ("content", self.content),
            ("source_id", self.source_id),
        ):
            if not value.strip():
                raise ValueError(f"{name} 不能为空")
        if self.token_count <= 0:
            raise ValueError("token_count 必须大于 0")
        if self.ttl_seconds is not None and self.ttl_seconds <= 0:
            raise ValueError("ttl_seconds 必须大于 0")
        _require_timezone("observed_at", self.observed_at)

    def to_context_item(self, *, retrieved_at: datetime) -> ContextItem:
        """把固定语料转换为可写入检索仓储的 ContextItem。"""

        _require_timezone("retrieved_at", retrieved_at)
        return ContextItem(
            id=self.id,
            workspace_id=self.workspace_id,
            content=self.content,
            token_count=self.token_count,
            source=ContextSource(
                kind=self.source_kind,
                source_id=self.source_id,
                observed_at=self.observed_at,
                locator=self.locator,
                version=self.version,
            ),
            priority=self.priority,
            ttl_seconds=self.ttl_seconds,
            injection_reason=ContextInjectionReason.HYBRID_RETRIEVAL,
            retrieved_at=retrieved_at,
            metadata=self.metadata or {},
        )


@dataclass(frozen=True, slots=True)
class RetrievalEvalDataset:
    """聚合版本化检索用例和固定索引语料。"""

    version: str
    cases: tuple[RetrievalEvalCase, ...]
    documents: tuple[RetrievalEvalDocument, ...]

    def __post_init__(self) -> None:
        """校验数据集版本、唯一性、租户归属和相关项闭包。"""

        if not self.version.strip():
            raise ValueError("version 不能为空")
        case_map = _unique_by_id(self.cases, label="评测用例")
        document_map = _unique_by_id(self.documents, label="评测文档")
        if not case_map:
            raise ValueError("评测用例不能为空")
        if not document_map:
            raise ValueError("评测语料不能为空")
        for case in self.cases:
            for item_id in case.relevant_item_ids:
                document = document_map.get(item_id)
                if document is None:
                    raise ValueError(f"相关项未出现在评测语料中: {item_id}")
                if document.workspace_id != case.workspace_id:
                    raise ValueError(f"相关项租户与用例不一致: {item_id}")


@dataclass(frozen=True, slots=True)
class RetrievalEvalObservation:
    """保存一次评测运行对单条用例返回的有序候选。"""

    case_id: str
    candidates: tuple[RetrievedContext, ...]

    def __post_init__(self) -> None:
        """要求观测结果关联明确用例。"""

        if not self.case_id.strip():
            raise ValueError("case_id 不能为空")


@dataclass(frozen=True, slots=True)
class RetrievalEvalCaseMetrics:
    """记录单条用例的可解释检索指标。"""

    case_id: str
    recall_at_k: float | None
    reciprocal_rank: float | None
    evidence_freshness_at_k: float | None
    source_coverage_at_k: float | None
    no_result_passed: bool | None
    tenant_leak_count: int
    returned_count: int


@dataclass(frozen=True, slots=True)
class RetrievalEvalReport:
    """汇总数据集级 Recall、MRR、新鲜度和隔离指标。"""

    dataset_version: str
    case_count: int
    recall_at_k: float
    mean_reciprocal_rank: float
    evidence_freshness_at_k: float
    source_coverage_at_k: float
    no_result_accuracy: float
    tenant_leakage_rate: float
    case_metrics: tuple[RetrievalEvalCaseMetrics, ...]


class RetrievalEvalRetriever(Protocol):
    """声明评测运行器可调用的受策略约束检索能力。"""

    async def retrieve(
        self,
        request: HybridSearchRequest,
        policy: ContextPolicy,
    ) -> ContextSelection:
        """执行一次可观测的上下文检索。"""

        ...


class ContextRetrievalEvalRunner:
    """在已索引评测语料上逐条执行查询并汇总指标。"""

    def __init__(
        self,
        retriever: RetrievalEvalRetriever,
        evaluator: "ContextRetrievalEvaluator | None" = None,
    ) -> None:
        """注入待评测检索实现和确定性指标计算器。"""

        self.retriever = retriever
        self.evaluator = evaluator or ContextRetrievalEvaluator()

    async def run(
        self,
        dataset: RetrievalEvalDataset,
        policy: ContextPolicy,
    ) -> RetrievalEvalReport:
        """使用用例时间和 Top-K 参数运行完整版本化数据集。"""

        observations: list[RetrievalEvalObservation] = []
        for case in dataset.cases:
            selection = await self.retriever.retrieve(
                HybridSearchRequest(
                    workspace_id=case.workspace_id,
                    query_text=case.query_text,
                    limit=case.top_k,
                    candidate_pool=max(40, case.top_k * 5),
                    retrieved_at=case.observed_at,
                ),
                policy,
            )
            observations.append(
                RetrievalEvalObservation(
                    case_id=case.id,
                    candidates=selection.items,
                )
            )
        return self.evaluator.evaluate(
            dataset.version,
            dataset.cases,
            observations,
        )


class ContextRetrievalEvaluator:
    """对确定的用例和检索观测计算可复现离线指标。"""

    def evaluate(
        self,
        dataset_version: str,
        cases: Sequence[RetrievalEvalCase],
        observations: Sequence[RetrievalEvalObservation],
    ) -> RetrievalEvalReport:
        """严格对齐用例与观测后计算宏平均和安全指标。"""

        if not dataset_version.strip():
            raise ValueError("dataset_version 不能为空")
        case_map = _unique_by_id(cases, label="评测用例")
        observation_map = _unique_by_id(observations, label="评测观测", id_field="case_id")
        if set(case_map) != set(observation_map):
            missing = sorted(set(case_map) - set(observation_map))
            extra = sorted(set(observation_map) - set(case_map))
            raise ValueError(f"评测用例与观测不一致: missing={missing}, extra={extra}")

        metrics = tuple(self._evaluate_case(case, observation_map[case.id]) for case in cases)
        return RetrievalEvalReport(
            dataset_version=dataset_version,
            case_count=len(cases),
            recall_at_k=_average_defined(metrics, "recall_at_k"),
            mean_reciprocal_rank=_average_defined(metrics, "reciprocal_rank"),
            evidence_freshness_at_k=_average_defined(
                metrics,
                "evidence_freshness_at_k",
            ),
            source_coverage_at_k=_average_defined(metrics, "source_coverage_at_k"),
            no_result_accuracy=_average_booleans(metrics),
            tenant_leakage_rate=_tenant_leakage_rate(metrics),
            case_metrics=metrics,
        )

    @staticmethod
    def _evaluate_case(
        case: RetrievalEvalCase,
        observation: RetrievalEvalObservation,
    ) -> RetrievalEvalCaseMetrics:
        """计算单条用例 Top-K 命中、新鲜度、来源覆盖和租户泄漏。"""

        candidates = observation.candidates
        top_candidates = candidates[: case.top_k]
        safe_top = tuple(
            candidate
            for candidate in top_candidates
            if candidate.item.workspace_id == case.workspace_id
        )
        tenant_leaks = sum(
            candidate.item.workspace_id != case.workspace_id for candidate in candidates
        )
        relevant_ids = set(case.relevant_item_ids)
        hit_ids = {candidate.item.id for candidate in safe_top if candidate.item.id in relevant_ids}

        recall: float | None = None
        reciprocal_rank: float | None = None
        freshness: float | None = None
        if relevant_ids:
            recall = len(hit_ids) / len(relevant_ids)
            first_rank = next(
                (
                    rank
                    for rank, candidate in enumerate(top_candidates, start=1)
                    if candidate.item.workspace_id == case.workspace_id
                    and candidate.item.id in relevant_ids
                ),
                None,
            )
            reciprocal_rank = 0.0 if first_rank is None else 1.0 / first_rank
            if case.max_relevant_age_seconds is not None:
                fresh_ids = {
                    candidate.item.id
                    for candidate in safe_top
                    if candidate.item.id in relevant_ids and _is_fresh(case, candidate)
                }
                freshness = len(fresh_ids) / len(relevant_ids)

        source_coverage: float | None = None
        if case.required_source_kinds:
            returned_kinds = {candidate.item.source.kind for candidate in safe_top}
            source_coverage = len(set(case.required_source_kinds) & returned_kinds) / len(
                case.required_source_kinds
            )

        no_result_passed: bool | None = None
        if case.expected_no_results:
            no_result_passed = not candidates

        return RetrievalEvalCaseMetrics(
            case_id=case.id,
            recall_at_k=recall,
            reciprocal_rank=reciprocal_rank,
            evidence_freshness_at_k=freshness,
            source_coverage_at_k=source_coverage,
            no_result_passed=no_result_passed,
            tenant_leak_count=tenant_leaks,
            returned_count=len(candidates),
        )


def _is_fresh(case: RetrievalEvalCase, candidate: RetrievedContext) -> bool:
    """按用例观测时间判断相关证据是否处于允许时窗。"""

    if case.max_relevant_age_seconds is None:
        return True
    age_seconds = (case.observed_at - candidate.item.source.observed_at).total_seconds()
    return 0 <= age_seconds <= case.max_relevant_age_seconds


def _unique_by_id[T](
    values: Sequence[T],
    *,
    label: str,
    id_field: str = "id",
) -> dict[str, T]:
    """把对象序列转换为唯一 ID 映射并拒绝重复项。"""

    result: dict[str, T] = {}
    for value in values:
        value_id = getattr(value, id_field)
        if not isinstance(value_id, str):
            raise TypeError(f"{label} ID 必须是字符串")
        if value_id in result:
            raise ValueError(f"{label}包含重复 ID: {value_id}")
        result[value_id] = value
    return result


def _average_defined(
    metrics: Sequence[RetrievalEvalCaseMetrics],
    field_name: str,
) -> float:
    """对有定义的浮点指标做宏平均；无适用用例时返回零。"""

    values = [getattr(metric, field_name) for metric in metrics]
    defined = [value for value in values if value is not None]
    return 0.0 if not defined else sum(defined) / len(defined)


def _average_booleans(metrics: Sequence[RetrievalEvalCaseMetrics]) -> float:
    """计算无结果用例准确率；无适用用例时返回零。"""

    values = [metric.no_result_passed for metric in metrics]
    defined = [value for value in values if value is not None]
    return 0.0 if not defined else sum(defined) / len(defined)


def _tenant_leakage_rate(metrics: Sequence[RetrievalEvalCaseMetrics]) -> float:
    """按全部返回候选计算跨租户泄漏率。"""

    returned_count = sum(metric.returned_count for metric in metrics)
    if returned_count == 0:
        return 0.0
    return sum(metric.tenant_leak_count for metric in metrics) / returned_count


def _require_timezone(name: str, value: datetime) -> None:
    """要求评测时间包含时区。"""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 必须包含时区")
