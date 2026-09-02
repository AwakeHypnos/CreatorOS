"""运行在自研可恢复 Runtime 上的纵向 MVP 工作流。"""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, cast
from uuid import NAMESPACE_URL, uuid4, uuid5

from creatoros.application.agent_runtime import (
    AgentRuntime,
    AgentWorkflow,
    StepPolicy,
    StepResult,
)
from creatoros.application.agent_runtime_ports import AgentRuntimeStore
from creatoros.application.context_retrieval import (
    ContextSelection,
    HybridSearchRequest,
    RetrievedContext,
)
from creatoros.application.jit_retrieval import (
    ContextRetriever,
    JITRetrievalRequest,
    JITRetrievalService,
)
from creatoros.application.ports import LLMPort, VerticalMVPRepository
from creatoros.application.services import (
    PLATFORMS,
    GeneratedContent,
    RiskService,
    VerticalMVPService,
)
from creatoros.domain.agent_runtime import (
    AgentRunStatus,
    AgentState,
    Artifact,
    ArtifactKind,
    JsonValue,
    ToolCall,
    ToolCallStatus,
)
from creatoros.domain.context import (
    ContextInjectionReason,
    ContextItem,
    ContextPolicy,
    ContextPriority,
    ContextSource,
    ContextSourceKind,
)
from creatoros.domain.models import utc_now


class ScoreNichesStep:
    """使用透明规则计算候选赛道，不产生外部副作用。"""

    name = "score_niches"

    async def run(self, state: AgentState) -> StepResult:
        """从初始输入读取画像并保存可恢复的评分结果。"""

        profile = _object_value(state.input_data.get("profile"), "profile")
        candidates = VerticalMVPService._score_niches(
            cast(list[str], profile.get("skills", [])),
            cast(list[str], profile.get("resources", [])),
            cast(int, profile.get("weekly_hours", 0)),
        )
        return StepResult(
            next_step="select_context",
            state_updates={"niche_candidates": cast(JsonValue, candidates)},
        )


class FrozenEvidenceContextRetriever:
    """为 SQLite 演示和恢复测试提供显式标记的冻结证据回退检索。"""

    def __init__(self, items: tuple[ContextItem, ...]) -> None:
        """保存创建 Run 时冻结的同租户证据快照。"""

        self.items = items

    async def retrieve(
        self,
        request: HybridSearchRequest,
        policy: ContextPolicy,
    ) -> ContextSelection:
        """按固定顺序和 ContextPolicy 选择证据，不伪装成向量检索。"""

        at = request.observation_time()
        selected: list[RetrievedContext] = []
        total_tokens = 0
        eligible_count = 0
        for rank, item in enumerate(self.items, start=1):
            if item.workspace_id != request.workspace_id:
                raise ValueError("冻结证据包含其他工作空间数据")
            if not policy.accepts(item, at=at):
                continue
            eligible_count += 1
            if len(selected) >= min(request.limit, policy.max_items):
                continue
            if total_tokens + item.token_count > policy.max_total_tokens:
                continue
            selected.append(
                RetrievedContext(
                    item=item,
                    score=1.0 / (request.rrf_k + rank),
                    keyword_rank=rank,
                )
            )
            total_tokens += item.token_count
        return ContextSelection(
            items=tuple(selected),
            total_tokens=total_tokens,
            omitted_candidates=max(0, eligible_count - len(selected)),
            embedding_provider="none",
            embedding_model="frozen-input-order-v1",
            embedding_dimensions=0,
        )


class SelectContextStep:
    """在生成前按显式缺口执行 JIT 上下文选择并写入 Trace。"""

    name = "select_context"

    def __init__(
        self,
        retriever: ContextRetriever | None = None,
        policy: ContextPolicy | None = None,
        workspace_id: str | None = None,
    ) -> None:
        """注入可替换混合检索器；未注入时使用冻结证据回退。"""

        if workspace_id is not None and not workspace_id.strip():
            raise ValueError("workspace_id 不能是空白字符串")
        self.retriever = retriever
        self.workspace_id = workspace_id
        self.policy = policy or ContextPolicy(
            max_total_tokens=4_000,
            max_items=8,
            max_item_tokens=2_000,
            minimum_priority=ContextPriority.LOW,
        )

    async def run(self, state: AgentState) -> StepResult:
        """只为当前生成步骤补充必需证据，并记录来源、预算和注入原因。"""

        profile = _object_value(state.input_data.get("profile"), "profile")
        evidence = _selected_evidence(state)
        candidates = _list_value(state.state_data.get("niche_candidates"), "niche_candidates")
        workspace_id = _state_workspace_id(state, fallback=self.workspace_id)
        retrieved_at = utc_now()
        query_text = _context_query(profile, candidates)
        retriever = self.retriever or FrozenEvidenceContextRetriever(
            tuple(
                _context_item_from_evidence(
                    workspace_id,
                    item,
                    retrieved_at=retrieved_at,
                )
                for item in evidence
            )
        )
        result = await JITRetrievalService(retriever).retrieve_if_needed(
            JITRetrievalRequest(
                workspace_id=workspace_id,
                query_text=query_text,
                reason="内容生成前需要可引用证据",
                required_source_kinds=(ContextSourceKind.EVIDENCE,),
                limit=self.policy.max_items,
                candidate_pool=max(40, self.policy.max_items * 5),
                retrieved_at=retrieved_at,
            ),
            (),
            self.policy,
        )
        if result.selection is None:
            raise ValueError("JIT 检索未返回上下文选择结果")
        if result.missing_source_kinds:
            missing = ", ".join(kind.value for kind in result.missing_source_kinds)
            raise ValueError(f"上下文缺口未满足：{missing}")
        selection = result.selection
        selected_evidence = [_context_payload(candidate.item) for candidate in selection.items]
        context_trace = [
            {
                "context_item_id": candidate.item.id,
                "source_kind": candidate.item.source.kind.value,
                "source_id": candidate.item.source.source_id,
                "observed_at": candidate.item.source.observed_at.isoformat(),
                "token_count": candidate.item.token_count,
                "priority": int(candidate.item.priority),
                "ttl_seconds": candidate.item.ttl_seconds,
                "injection_reason": candidate.item.injection_reason.value,
                "score": candidate.score,
            }
            for candidate in selection.items
        ]
        completed_at = utc_now()
        tool_call = ToolCall(
            id=str(uuid4()),
            run_id=state.run_id,
            step_id=self.name,
            tool_name="context.jit_retrieve",
            idempotency_key=(f"{state.run_id}:{self.name}:checkpoint-{state.checkpoint_version}"),
            arguments={
                "query_text": query_text,
                "reason": result.reason,
                "required_source_kinds": [ContextSourceKind.EVIDENCE.value],
                "max_items": self.policy.max_items,
                "max_total_tokens": self.policy.max_total_tokens,
            },
            status=ToolCallStatus.SUCCEEDED,
            result={
                "selected_item_ids": [item["id"] for item in selected_evidence],
                "total_tokens": selection.total_tokens,
                "omitted_candidates": selection.omitted_candidates,
                "embedding_provider": selection.embedding_provider,
                "embedding_model": selection.embedding_model,
                "embedding_dimensions": selection.embedding_dimensions,
            },
            requested_at=retrieved_at,
            started_at=retrieved_at,
            completed_at=completed_at,
        )
        return StepResult(
            next_step="generate_content",
            state_updates={
                "selected_context": cast(JsonValue, selected_evidence),
                "context_trace": cast(JsonValue, context_trace),
            },
            tool_calls=(tool_call,),
        )


class GenerateContentStep:
    """调用受控模型端口并保存经过 Schema 校验的结构化内容。"""

    name = "generate_content"

    def __init__(self, llm: LLMPort, timeout_seconds: float) -> None:
        """注入模型端口和与 Runtime 策略一致的超时值。"""

        self.llm = llm
        self.timeout_seconds = timeout_seconds

    async def run(self, state: AgentState) -> StepResult:
        """生成四平台内容，并把实际 Token 用量和 Tool 事实交给 Runtime。"""

        profile = _object_value(state.input_data.get("profile"), "profile")
        evidence = _selected_evidence(state)
        candidates = _list_value(state.state_data.get("niche_candidates"), "niche_candidates")
        context = {
            "profile": profile,
            "niche_candidates": candidates,
            "evidence": evidence,
        }
        requested_at = utc_now()
        generation = await self.llm.generate_content(context)
        generated = GeneratedContent.model_validate(generation.content)
        missing_platforms = sorted(set(PLATFORMS) - set(generated.variants))
        if missing_platforms:
            raise ValueError(f"模型缺少平台变体：{', '.join(missing_platforms)}")
        completed_at = utc_now()
        tool_call = ToolCall(
            id=str(uuid4()),
            run_id=state.run_id,
            step_id=self.name,
            tool_name="llm.generate_content",
            idempotency_key=(f"{state.run_id}:{self.name}:checkpoint-{state.checkpoint_version}"),
            arguments={
                "provider": self.llm.name,
                "evidence_ids": cast(
                    JsonValue,
                    [item.get("id") for item in evidence],
                ),
            },
            status=ToolCallStatus.SUCCEEDED,
            timeout_seconds=self.timeout_seconds,
            result={
                "topic": generated.topic,
                "platforms": cast(JsonValue, sorted(generated.variants)),
            },
            requested_at=requested_at,
            started_at=requested_at,
            completed_at=completed_at,
        )
        return StepResult(
            next_step="persist_content",
            state_updates={"generated_content": cast(JsonValue, generated.model_dump(mode="json"))},
            usage=generation.usage,
            tool_calls=(tool_call,),
        )


class PersistContentStep:
    """通过确定性应用仓储幂等保存内容聚合与 Artifact 引用。"""

    name = "persist_content"

    def __init__(
        self,
        repository: VerticalMVPRepository,
        risk_service: RiskService | None = None,
    ) -> None:
        """注入租户仓储和确定性风险规则。"""

        self.repository = repository
        self.risk_service = risk_service or RiskService()

    async def run(self, state: AgentState) -> StepResult:
        """重放安全地落库内容，并生成最终证据契约。"""

        generated = GeneratedContent.model_validate(
            _object_value(state.state_data.get("generated_content"), "generated_content")
        )
        evidence = _selected_evidence(state)
        candidates = _list_value(state.state_data.get("niche_candidates"), "niche_candidates")
        evidence_ids = [cast(str, item["id"]) for item in evidence]
        risk = self.risk_service.review(
            generated.canonical_text,
            [cast(str, item["content"]) for item in evidence],
        )
        content_id = f"content-{state.run_id}"
        content = self.repository.create_content_bundle(
            topic=generated.topic,
            canonical_text=generated.canonical_text,
            fact_list=generated.fact_list,
            variants={
                key: value.model_dump(mode="json") for key, value in generated.variants.items()
            },
            risk_status=cast(str, risk["status"]),
            risk_items=cast(list[dict[str, Any]], risk["items"]),
            content_id=content_id,
        )
        contract: dict[str, JsonValue] = {
            "conclusion": f"建议围绕“{generated.topic}”完成一轮多平台验证",
            "evidence_ids": cast(JsonValue, evidence_ids),
            "confidence": "medium",
            "assumptions": ["用户导入的证据可用于本次内容策划"],
            "limitations": ["当前样本不足以判断内容效果因果"],
            "recommended_actions": ["审核四个平台变体并选择发布方式"],
        }
        output: dict[str, JsonValue] = {
            "niche_candidates": cast(JsonValue, candidates),
            "content_item_id": content.id,
            "risk_review": cast(JsonValue, risk),
            "evidence_contract": contract,
        }
        artifact_bytes = json.dumps(
            generated.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
        ).encode()
        artifact = Artifact(
            id=f"artifact-{state.run_id}",
            run_id=state.run_id,
            step_id=self.name,
            kind=ArtifactKind.JSON,
            name="vertical-mvp-content",
            locator=f"creatoros://content-items/{content.id}",
            media_type="application/json",
            size_bytes=len(artifact_bytes),
            sha256=hashlib.sha256(artifact_bytes).hexdigest(),
            metadata={
                "risk_status": cast(str, risk["status"]),
                "evidence_count": len(evidence_ids),
            },
        )
        return StepResult(next_step=None, output_updates=output, artifacts=(artifact,))


class VerticalMVPAgentService:
    """创建或恢复纵向 MVP Run，并保持原 API 的同步响应契约。"""

    workflow_name = "vertical-mvp"
    workflow_version = "3"
    model_timeout_seconds = 60.0

    def __init__(
        self,
        repository: VerticalMVPRepository,
        llm: LLMPort,
        store: AgentRuntimeStore,
        context_retriever: ContextRetriever | None = None,
    ) -> None:
        """组装与框架无关的四个步骤和最小自研 Runtime。"""

        self.repository = repository
        self.llm = llm
        workflow = AgentWorkflow(
            name=self.workflow_name,
            version=self.workflow_version,
            start_step=ScoreNichesStep.name,
            steps={
                ScoreNichesStep.name: ScoreNichesStep(),
                SelectContextStep.name: SelectContextStep(
                    context_retriever,
                    workspace_id=repository.workspace_id,
                ),
                GenerateContentStep.name: GenerateContentStep(
                    llm,
                    self.model_timeout_seconds,
                ),
                PersistContentStep.name: PersistContentStep(repository),
            },
            step_policies={
                GenerateContentStep.name: StepPolicy(
                    timeout_seconds=self.model_timeout_seconds,
                    max_attempts=2,
                )
            },
        )
        self.runtime = AgentRuntime(store, workflow)
        self.store = store

    async def run(self, *, idempotency_key: str | None = None) -> dict[str, Any]:
        """按幂等键创建或恢复 Run，完成后返回原纵向工作流字段。"""

        run_id = self._run_id(idempotency_key)
        try:
            self.store.load_state(run_id)
        except LookupError:
            self.runtime.create(
                thread_id=f"vertical-mvp:{run_id}",
                run_id=run_id,
                input_data=self._load_input(),
            )
        state = await self.runtime.run(run_id)
        if state.status is not AgentRunStatus.SUCCEEDED:
            raise ValueError(f"工作流执行失败：{state.last_error or state.status.value}")
        self.repository.enqueue_memory_extraction(state.run_id, state.thread_id)
        return {"run_id": state.run_id, **cast(dict[str, Any], state.output_data)}

    def _load_input(self) -> dict[str, JsonValue]:
        """在创建 Run 前冻结本次执行使用的画像与证据快照。"""

        profile = self.repository.get_profile()
        evidence = self.repository.list_evidence()
        if profile is None:
            raise ValueError("请先填写创作者画像")
        if not evidence:
            raise ValueError("证据不足：请先导入至少一条带来源和观测时间的证据")
        return {
            "workspace_id": self.repository.workspace_id,
            "provider": self.llm.name,
            "profile": {
                "goals": profile.goals,
                "skills": cast(JsonValue, profile.skills),
                "resources": cast(JsonValue, profile.resources),
                "audience": profile.audience,
                "weekly_hours": profile.weekly_hours,
            },
            "evidence": cast(
                JsonValue,
                [VerticalMVPService._serialize_evidence(item) for item in evidence],
            ),
        }

    def _run_id(self, idempotency_key: str | None) -> str:
        """为显式幂等键生成租户隔离的稳定 Run ID。"""

        if idempotency_key is None:
            return str(uuid4())
        normalized = idempotency_key.strip()
        if not normalized:
            raise ValueError("Idempotency-Key 不能为空")
        if len(normalized) > 255:
            raise ValueError("Idempotency-Key 不能超过 255 个字符")
        namespace_value = (
            f"creatoros://{self.repository.workspace_id}/{self.workflow_name}/{normalized}"
        )
        return str(uuid5(NAMESPACE_URL, namespace_value))


def _selected_evidence(state: AgentState) -> list[dict[str, Any]]:
    """读取 JIT 选择结果，并兼容从旧版 checkpoint 恢复的冻结输入。"""

    selected = state.state_data.get("selected_context")
    if selected is None:
        return _object_list(state.input_data.get("evidence"), "evidence")
    return _object_list(selected, "selected_context")


def _state_workspace_id(state: AgentState, *, fallback: str | None = None) -> str:
    """读取冻结租户标识，并兼容升级前尚未执行的 checkpoint。"""

    value = state.input_data.get("workspace_id")
    if isinstance(value, str) and value.strip():
        return value
    if fallback is not None:
        return fallback
    raise ValueError("checkpoint 缺少 workspace_id")


def _context_query(profile: dict[str, Any], candidates: list[Any]) -> str:
    """从用户目标和候选赛道构造可追踪的 JIT 检索查询。"""

    goals = str(profile.get("goals", "")).strip()
    candidate_names = [
        str(candidate.get("name", "")).strip()
        for candidate in candidates
        if isinstance(candidate, dict) and str(candidate.get("name", "")).strip()
    ]
    return f"创作目标：{goals}；候选赛道：{'、'.join(candidate_names)}"


def _context_item_from_evidence(
    workspace_id: str,
    evidence: dict[str, Any],
    *,
    retrieved_at: datetime,
) -> ContextItem:
    """把冻结证据转换为带来源、Token、TTL 和优先级的 ContextItem。"""

    item_id = _required_string(evidence, "id")
    content = _required_string(evidence, "content")
    confidence = str(evidence.get("confidence", "medium"))
    priority = ContextPriority.HIGH if confidence.lower() == "high" else ContextPriority.NORMAL
    return ContextItem(
        id=item_id,
        workspace_id=workspace_id,
        content=content,
        token_count=max(1, len(content)),
        source=ContextSource(
            kind=ContextSourceKind.EVIDENCE,
            source_id=_required_string(evidence, "source_id"),
            observed_at=_required_datetime(evidence, "observed_at"),
        ),
        priority=priority,
        ttl_seconds=2_592_000,
        injection_reason=ContextInjectionReason.HYBRID_RETRIEVAL,
        retrieved_at=retrieved_at,
        metadata={
            "title": _required_string(evidence, "title"),
            "source_type": str(evidence.get("source_type", "unknown")),
            "confidence": confidence,
        },
    )


def _context_payload(item: ContextItem) -> dict[str, JsonValue]:
    """生成模型可消费且保留注入审计信息的证据载荷。"""

    return {
        "id": item.id,
        "title": _metadata_string(item, "title", item.source.source_id),
        "content": item.content,
        "source_type": _metadata_string(item, "source_type", item.source.kind.value),
        "source_id": item.source.source_id,
        "observed_at": item.source.observed_at.isoformat(),
        "confidence": _metadata_string(item, "confidence", "unknown"),
        "context": {
            "token_count": item.token_count,
            "priority": int(item.priority),
            "ttl_seconds": item.ttl_seconds,
            "injection_reason": item.injection_reason.value,
            "retrieved_at": item.retrieved_at.isoformat(),
        },
    }


def _metadata_string(item: ContextItem, name: str, default: str) -> str:
    """从 ContextItem 元数据读取字符串，缺失时使用可追踪默认值。"""

    value = item.metadata.get(name)
    return value if isinstance(value, str) and value.strip() else default


def _required_string(value: dict[str, Any], field_name: str) -> str:
    """读取证据快照中的必填字符串。"""

    field_value = value.get(field_name)
    if not isinstance(field_value, str) or not field_value.strip():
        raise ValueError(f"证据字段 {field_name} 必须是非空字符串")
    return field_value


def _required_datetime(value: dict[str, Any], field_name: str) -> datetime:
    """读取证据快照中的 ISO 8601 时间。"""

    field_value = value.get(field_name)
    if not isinstance(field_value, str):
        raise ValueError(f"证据字段 {field_name} 必须是 ISO 8601 字符串")
    try:
        parsed = datetime.fromisoformat(field_value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"证据字段 {field_name} 不是合法 ISO 8601 时间") from error
    # SQLite 会丢失 timezone=True 的时区标记；数据库时间契约统一按 UTC 还原。
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _object_value(value: JsonValue | None, field_name: str) -> dict[str, Any]:
    """读取 checkpoint 中必须为对象的字段并拒绝损坏状态。"""

    if not isinstance(value, dict):
        raise ValueError(f"checkpoint 字段 {field_name} 不是对象")
    return cast(dict[str, Any], value)


def _object_list(value: JsonValue | None, field_name: str) -> list[dict[str, Any]]:
    """读取 checkpoint 中必须为对象列表的字段。"""

    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"checkpoint 字段 {field_name} 不是对象列表")
    return cast(list[dict[str, Any]], value)


def _list_value(value: JsonValue | None, field_name: str) -> list[Any]:
    """读取 checkpoint 中必须为列表的字段。"""

    if not isinstance(value, list):
        raise ValueError(f"checkpoint 字段 {field_name} 不是列表")
    return cast(list[Any], value)
