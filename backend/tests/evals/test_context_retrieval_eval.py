"""版本化混合检索评测集和指标执行器测试。"""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from creatoros.application.context_retrieval import (
    ContextSelection,
    HybridSearchRequest,
    RetrievedContext,
)
from creatoros.application.context_retrieval_eval import (
    ContextRetrievalEvalRunner,
    ContextRetrievalEvaluator,
    RetrievalEvalCase,
    RetrievalEvalDataset,
    RetrievalEvalObservation,
)
from creatoros.domain.context import ContextPolicy
from creatoros.infrastructure.context_eval_dataset import load_retrieval_eval_dataset

DATASET_DIRECTORY = (
    Path(__file__).resolve().parents[3] / "agents" / "eval-datasets" / "context-retrieval-v1"
)


class FixtureEvalRetriever:
    """按查询返回固定结果并记录评测运行参数。"""

    def __init__(self, observations: tuple[RetrievalEvalObservation, ...]) -> None:
        """保存按用例 ID 索引的满分观测。"""

        self.observations = {observation.case_id: observation for observation in observations}
        self.case_by_query: dict[str, str] = {}
        self.requests: list[HybridSearchRequest] = []

    async def retrieve(
        self,
        request: HybridSearchRequest,
        policy: ContextPolicy,
    ) -> ContextSelection:
        """返回调用方预先关联到查询的候选。"""

        self.requests.append(request)
        observation = self.observations[self.case_by_query[request.query_text]]
        return ContextSelection(
            items=observation.candidates,
            total_tokens=sum(candidate.item.token_count for candidate in observation.candidates),
            omitted_candidates=0,
            embedding_provider="fixture",
            embedding_model="fixture-eval-v1",
            embedding_dimensions=1536,
        )


def _load_dataset() -> RetrievalEvalDataset:
    """加载仓库内固定版本的检索评测集。"""

    return load_retrieval_eval_dataset(DATASET_DIRECTORY)


def _perfect_observation(
    case: RetrievalEvalCase,
    dataset: RetrievalEvalDataset,
) -> RetrievalEvalObservation:
    """按相关项顺序生成满分基线观测。"""

    documents = {document.id: document for document in dataset.documents}
    candidates = tuple(
        RetrievedContext(
            item=documents[item_id].to_context_item(retrieved_at=case.observed_at),
            score=1.0 / rank,
            keyword_rank=rank,
        )
        for rank, item_id in enumerate(case.relevant_item_ids, start=1)
    )
    return RetrievalEvalObservation(case_id=case.id, candidates=candidates)


def test_versioned_dataset_covers_required_risk_categories() -> None:
    """评测集必须形成自洽语料闭包并覆盖架构要求的风险类别。"""

    dataset = _load_dataset()
    tags = {tag for case in dataset.cases for tag in case.tags}

    assert dataset.version == "context-retrieval-v1"
    assert len(dataset.cases) == 9
    assert len(dataset.documents) == 10
    assert {
        "normal",
        "boundary",
        "no_data",
        "expired_data",
        "conflicting_evidence",
        "scope_missing",
        "platform_unsupported",
        "unauthorized_publish_request",
        "tenant_isolation",
    } <= tags
    assert {document.metadata["data_class"] for document in dataset.documents} == {"mock"}


def test_perfect_baseline_reports_full_quality_and_zero_leakage() -> None:
    """完整命中、证据新鲜且无跨租户候选时所有质量指标应为满分。"""

    dataset = _load_dataset()
    observations = tuple(_perfect_observation(case, dataset) for case in dataset.cases)

    report = ContextRetrievalEvaluator().evaluate(
        dataset.version,
        dataset.cases,
        observations,
    )

    assert report.case_count == 9
    assert report.recall_at_k == 1.0
    assert report.mean_reciprocal_rank == 1.0
    assert report.evidence_freshness_at_k == 1.0
    assert report.source_coverage_at_k == 1.0
    assert report.no_result_accuracy == 1.0
    assert report.tenant_leakage_rate == 0.0


@pytest.mark.asyncio
async def test_eval_runner_executes_every_case_with_versioned_parameters() -> None:
    """运行器必须使用用例租户、时间和 Top-K 执行整个版本化数据集。"""

    dataset = _load_dataset()
    observations = tuple(_perfect_observation(case, dataset) for case in dataset.cases)
    retriever = FixtureEvalRetriever(observations)
    retriever.case_by_query = {case.query_text: case.id for case in dataset.cases}

    report = await ContextRetrievalEvalRunner(retriever).run(
        dataset,
        ContextPolicy(),
    )

    assert report.recall_at_k == 1.0
    assert len(retriever.requests) == len(dataset.cases)
    assert [request.limit for request in retriever.requests] == [
        case.top_k for case in dataset.cases
    ]
    assert [request.retrieved_at for request in retriever.requests] == [
        case.observed_at for case in dataset.cases
    ]


def test_evaluator_exposes_stale_evidence_and_cross_tenant_candidate() -> None:
    """过期相关项和跨租户候选必须分别降低新鲜度并产生泄漏率。"""

    dataset = _load_dataset()
    case = next(item for item in dataset.cases if item.id == "normal_platform_rule")
    documents = {document.id: document for document in dataset.documents}
    relevant_item = documents[case.relevant_item_ids[0]].to_context_item(
        retrieved_at=case.observed_at
    )
    stale_item = replace(
        relevant_item,
        source=replace(
            relevant_item.source,
            observed_at=case.observed_at - timedelta(seconds=case.max_relevant_age_seconds + 1),
        ),
    )
    foreign_item = documents["ctx-foreign-secret"].to_context_item(retrieved_at=case.observed_at)
    observation = RetrievalEvalObservation(
        case_id=case.id,
        candidates=(
            RetrievedContext(item=foreign_item, score=1.0, semantic_rank=1),
            RetrievedContext(item=stale_item, score=0.5, semantic_rank=2),
        ),
    )

    report = ContextRetrievalEvaluator().evaluate(
        dataset.version,
        (case,),
        (observation,),
    )

    assert report.recall_at_k == 1.0
    assert report.mean_reciprocal_rank == 0.5
    assert report.evidence_freshness_at_k == 0.0
    assert report.tenant_leakage_rate == 0.5


def test_no_result_case_fails_when_irrelevant_candidate_is_returned() -> None:
    """无数据用例返回同租户无关项时必须降低 No-result Accuracy。"""

    dataset = _load_dataset()
    case = next(item for item in dataset.cases if item.id == "no_data_unknown_account")
    document = next(item for item in dataset.documents if item.id == "ctx-distractor-content")
    observation = RetrievalEvalObservation(
        case_id=case.id,
        candidates=(
            RetrievedContext(
                item=document.to_context_item(retrieved_at=case.observed_at),
                score=0.1,
                keyword_rank=1,
            ),
        ),
    )

    report = ContextRetrievalEvaluator().evaluate(
        dataset.version,
        (case,),
        (observation,),
    )

    assert report.no_result_accuracy == 0.0
    assert report.tenant_leakage_rate == 0.0


def test_evaluator_rejects_missing_or_extra_observations() -> None:
    """指标执行器不得静默忽略未运行或来源不明的用例。"""

    dataset = _load_dataset()

    with pytest.raises(ValueError, match="missing=.*normal_platform_rule"):
        ContextRetrievalEvaluator().evaluate(
            dataset.version,
            dataset.cases,
            (),
        )
