"""运行在自研可恢复 Runtime 上的纵向 MVP 工作流。"""

import hashlib
import json
from typing import Any, cast
from uuid import NAMESPACE_URL, uuid4, uuid5

from creatoros.application.agent_runtime import (
    AgentRuntime,
    AgentWorkflow,
    StepPolicy,
    StepResult,
)
from creatoros.application.agent_runtime_ports import AgentRuntimeStore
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
            next_step="generate_content",
            state_updates={"niche_candidates": cast(JsonValue, candidates)},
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
        evidence = _object_list(state.input_data.get("evidence"), "evidence")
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
            idempotency_key=(
                f"{state.run_id}:{self.name}:checkpoint-{state.checkpoint_version}"
            ),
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
            state_updates={
                "generated_content": cast(JsonValue, generated.model_dump(mode="json"))
            },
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
        evidence = _object_list(state.input_data.get("evidence"), "evidence")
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
                key: value.model_dump(mode="json")
                for key, value in generated.variants.items()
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
    workflow_version = "2"
    model_timeout_seconds = 60.0

    def __init__(
        self,
        repository: VerticalMVPRepository,
        llm: LLMPort,
        store: AgentRuntimeStore,
    ) -> None:
        """组装与框架无关的三个步骤和最小自研 Runtime。"""

        self.repository = repository
        self.llm = llm
        workflow = AgentWorkflow(
            name=self.workflow_name,
            version=self.workflow_version,
            start_step=ScoreNichesStep.name,
            steps={
                ScoreNichesStep.name: ScoreNichesStep(),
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
