"""研究、创作、审核三类受控子 Agent 的最小链式管线。"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast
from uuid import NAMESPACE_URL, uuid5

from creatoros.application.agent_delegation import (
    DelegatedAgentExecutor,
    ResolvedDelegationInput,
    TaskDelegationService,
)
from creatoros.domain.agent_delegation import (
    DelegatedAgentRole,
    DelegationContextRef,
    DelegationInputKind,
    DelegationPolicy,
    DelegationResult,
    DelegationTask,
)
from creatoros.domain.agent_runtime import AgentBudget, AgentUsage, JsonValue
from creatoros.domain.models import utc_now


class ResearchAgentExecutor:
    """只基于显式 Evidence/Context 引用生成带证据 ID 的研究摘要。"""

    role = DelegatedAgentRole.RESEARCHER

    async def execute(
        self,
        task: DelegationTask,
        inputs: Sequence[ResolvedDelegationInput],
    ) -> DelegationResult:
        """提取输入事实，不补造引用之外的外部结论。"""

        findings: list[str] = []
        evidence_ids: list[str] = []
        for item in inputs:
            if item.kind not in {
                DelegationInputKind.EVIDENCE,
                DelegationInputKind.CONTEXT_ITEM,
            }:
                continue
            content = item.payload.get("content")
            source_id = item.payload.get("id")
            if isinstance(content, str) and content.strip():
                findings.append(content.strip())
            if isinstance(source_id, str) and source_id.strip():
                evidence_ids.append(source_id)
        if not findings or not evidence_ids:
            raise ValueError("研究子 Agent 缺少可引用证据")
        unique_evidence = tuple(dict.fromkeys(evidence_ids))
        summary = f"已核验 {len(unique_evidence)} 条证据，形成 {len(findings)} 条研究发现"
        return DelegationResult(
            task_id=task.id,
            output_schema=task.output_schema,
            artifact_ids=(),
            evidence_ids=unique_evidence,
            summary=summary,
            usage=_usage(task, summary),
            completed_at=utc_now(),
            output_data={
                "findings": cast(JsonValue, findings),
                "evidence_ids": cast(JsonValue, list(unique_evidence)),
            },
        )


class CreationAgentExecutor:
    """只消费研究结果和显式 Brief，生成带证据链的内容草稿。"""

    role = DelegatedAgentRole.CREATOR

    async def execute(
        self,
        task: DelegationTask,
        inputs: Sequence[ResolvedDelegationInput],
    ) -> DelegationResult:
        """从研究输出构造草稿，不重新读取父线程 Evidence 集合。"""

        research = _single_result_input(inputs, "研究")
        output_data = _payload_object(research.payload.get("output_data"), "研究 output_data")
        findings = _string_list(output_data.get("findings"), "findings")
        evidence_ids = _string_list(output_data.get("evidence_ids"), "evidence_ids")
        draft = "\n".join(
            [
                "研究结论：",
                *[f"- {finding}" for finding in findings],
                "下一步：基于以上证据完成小步验证，不扩展无证据数值。",
            ]
        )
        summary = f"已根据研究结果生成 {len(findings)} 条事实支撑的内容草稿"
        return DelegationResult(
            task_id=task.id,
            output_schema=task.output_schema,
            artifact_ids=(),
            evidence_ids=tuple(dict.fromkeys(evidence_ids)),
            summary=summary,
            usage=_usage(task, draft),
            completed_at=utc_now(),
            output_data={
                "draft": draft,
                "evidence_ids": cast(JsonValue, evidence_ids),
            },
        )


class ReviewAgentExecutor:
    """只消费创作结果引用，执行确定性证据链完整性审核。"""

    role = DelegatedAgentRole.REVIEWER

    async def execute(
        self,
        task: DelegationTask,
        inputs: Sequence[ResolvedDelegationInput],
    ) -> DelegationResult:
        """在不获取父线程全量上下文的情况下输出审核结论。"""

        creation = _single_result_input(inputs, "创作")
        output_data = _payload_object(creation.payload.get("output_data"), "创作 output_data")
        draft = output_data.get("draft")
        if not isinstance(draft, str) or not draft.strip():
            raise ValueError("创作结果缺少 draft")
        evidence_ids = _string_list(output_data.get("evidence_ids"), "evidence_ids")
        verdict = "approved" if evidence_ids else "blocked"
        issues: list[str] = [] if evidence_ids else ["草稿缺少证据引用"]
        summary = "审核通过：草稿保留研究证据链" if not issues else issues[0]
        return DelegationResult(
            task_id=task.id,
            output_schema=task.output_schema,
            artifact_ids=(),
            evidence_ids=tuple(dict.fromkeys(evidence_ids)),
            summary=summary,
            usage=_usage(task, summary),
            completed_at=utc_now(),
            output_data={
                "verdict": verdict,
                "issues": cast(JsonValue, issues),
                "draft": draft,
                "evidence_ids": cast(JsonValue, evidence_ids),
            },
        )


@dataclass(frozen=True, slots=True)
class DelegatedContentPipelineResult:
    """聚合父流程需要的三项子 Agent 结果引用。"""

    research: DelegationResult
    creation: DelegationResult
    review: DelegationResult


class DelegatedContentPipeline:
    """按研究→创作→审核顺序委托任务，不共享父线程完整上下文。"""

    def __init__(
        self,
        delegation_service: TaskDelegationService,
        policies: Mapping[DelegatedAgentRole, DelegationPolicy],
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        """注入委托执行服务、三角色策略和任务时钟。"""

        if set(policies) != set(DelegatedAgentRole):
            raise ValueError("必须配置研究、创作、审核三类委托策略")
        self.delegation_service = delegation_service
        self.policies = policies
        self.now = now

    async def run(
        self,
        *,
        workspace_id: str,
        parent_run_id: str,
        parent_step_id: str,
        evidence_refs: Sequence[DelegationContextRef],
        user_brief_ref: DelegationContextRef | None = None,
        delegated_at: datetime | None = None,
    ) -> DelegatedContentPipelineResult:
        """创建三个独立信封，并仅把前一任务结果引用交给下一角色。"""

        if not evidence_refs:
            raise ValueError("研究委托必须包含 Evidence 或 ContextItem 引用")
        at = delegated_at or self.now()
        research_inputs = tuple(evidence_refs)
        if user_brief_ref is not None:
            research_inputs = (user_brief_ref, *research_inputs)
        research_task = self._task(
            workspace_id,
            parent_run_id,
            parent_step_id,
            DelegatedAgentRole.RESEARCHER,
            "核验显式证据并输出研究摘要",
            research_inputs,
            "creatoros.research-brief.v1",
            ("evidence.read", "context.search"),
            at,
        )
        research = await self.delegation_service.execute(
            research_task,
            self.policies[DelegatedAgentRole.RESEARCHER],
        )

        creation_inputs: tuple[DelegationContextRef, ...] = (
            _result_ref(research, "创作任务消费研究结果"),
        )
        if user_brief_ref is not None:
            creation_inputs = (user_brief_ref, *creation_inputs)
        creation_task = self._task(
            workspace_id,
            parent_run_id,
            parent_step_id,
            DelegatedAgentRole.CREATOR,
            "根据研究结果生成证据约束草稿",
            creation_inputs,
            "creatoros.content-draft.v1",
            ("llm.generate_content",),
            at,
        )
        creation = await self.delegation_service.execute(
            creation_task,
            self.policies[DelegatedAgentRole.CREATOR],
        )

        review_task = self._task(
            workspace_id,
            parent_run_id,
            parent_step_id,
            DelegatedAgentRole.REVIEWER,
            "审核草稿证据链并返回结构化 Verdict",
            (_result_ref(creation, "审核任务消费创作结果"),),
            "creatoros.review-verdict.v1",
            ("risk.review",),
            at,
        )
        review = await self.delegation_service.execute(
            review_task,
            self.policies[DelegatedAgentRole.REVIEWER],
        )
        return DelegatedContentPipelineResult(
            research=research,
            creation=creation,
            review=review,
        )

    def _task(
        self,
        workspace_id: str,
        parent_run_id: str,
        parent_step_id: str,
        role: DelegatedAgentRole,
        objective: str,
        input_refs: tuple[DelegationContextRef, ...],
        output_schema: str,
        allowed_tools: tuple[str, ...],
        at: datetime,
    ) -> DelegationTask:
        """为父 Run 和角色生成可重放的稳定任务信封。"""

        policy = self.policies[role]
        return DelegationTask(
            id=_task_id(parent_run_id, role),
            workspace_id=workspace_id,
            parent_run_id=parent_run_id,
            parent_step_id=parent_step_id,
            role=role,
            objective=objective,
            input_refs=input_refs,
            output_schema=output_schema,
            allowed_tools=allowed_tools,
            budget=policy.max_budget,
            created_at=at,
            updated_at=at,
            deadline_at=at + timedelta(seconds=policy.max_budget.max_elapsed_seconds),
        )


def default_delegation_policies() -> dict[DelegatedAgentRole, DelegationPolicy]:
    """返回研究、创作、审核三角色的最小权限策略。"""

    budgets = {
        DelegatedAgentRole.RESEARCHER: AgentBudget(
            max_steps=4,
            max_tool_calls=8,
            max_input_tokens=8_000,
            max_output_tokens=2_000,
            max_elapsed_seconds=60,
            max_cost_usd=2,
        ),
        DelegatedAgentRole.CREATOR: AgentBudget(
            max_steps=3,
            max_tool_calls=4,
            max_input_tokens=6_000,
            max_output_tokens=3_000,
            max_elapsed_seconds=60,
            max_cost_usd=2,
        ),
        DelegatedAgentRole.REVIEWER: AgentBudget(
            max_steps=3,
            max_tool_calls=4,
            max_input_tokens=4_000,
            max_output_tokens=1_000,
            max_elapsed_seconds=30,
            max_cost_usd=1,
        ),
    }
    return {
        DelegatedAgentRole.RESEARCHER: DelegationPolicy(
            role=DelegatedAgentRole.RESEARCHER,
            allowed_input_kinds=frozenset(
                {
                    DelegationInputKind.USER_BRIEF,
                    DelegationInputKind.EVIDENCE,
                    DelegationInputKind.CONTEXT_ITEM,
                }
            ),
            allowed_tools=frozenset({"evidence.read", "context.search"}),
            max_input_refs=12,
            max_context_tokens=8_000,
            max_budget=budgets[DelegatedAgentRole.RESEARCHER],
        ),
        DelegatedAgentRole.CREATOR: DelegationPolicy(
            role=DelegatedAgentRole.CREATOR,
            allowed_input_kinds=frozenset(
                {
                    DelegationInputKind.USER_BRIEF,
                    DelegationInputKind.DELEGATION_RESULT,
                    DelegationInputKind.STRATEGY_MEMORY,
                }
            ),
            allowed_tools=frozenset({"llm.generate_content"}),
            max_input_refs=6,
            max_context_tokens=6_000,
            max_budget=budgets[DelegatedAgentRole.CREATOR],
        ),
        DelegatedAgentRole.REVIEWER: DelegationPolicy(
            role=DelegatedAgentRole.REVIEWER,
            allowed_input_kinds=frozenset(
                {
                    DelegationInputKind.DELEGATION_RESULT,
                    DelegationInputKind.EVIDENCE,
                }
            ),
            allowed_tools=frozenset({"risk.review"}),
            max_input_refs=8,
            max_context_tokens=4_000,
            max_budget=budgets[DelegatedAgentRole.REVIEWER],
        ),
    }


def default_delegated_executors() -> dict[
    DelegatedAgentRole,
    DelegatedAgentExecutor,
]:
    """返回可替换的最小确定性角色执行器。"""

    return {
        DelegatedAgentRole.RESEARCHER: ResearchAgentExecutor(),
        DelegatedAgentRole.CREATOR: CreationAgentExecutor(),
        DelegatedAgentRole.REVIEWER: ReviewAgentExecutor(),
    }


def _single_result_input(
    inputs: Sequence[ResolvedDelegationInput],
    label: str,
) -> ResolvedDelegationInput:
    """读取下游角色唯一的 delegation_result 输入。"""

    results = [item for item in inputs if item.kind is DelegationInputKind.DELEGATION_RESULT]
    if len(results) != 1:
        raise ValueError(f"{label}结果引用必须恰好一条")
    return results[0]


def _payload_object(value: JsonValue | None, name: str) -> dict[str, JsonValue]:
    """读取委托结果中的必填 JSON 对象。"""

    if not isinstance(value, dict):
        raise ValueError(f"{name} 必须是对象")
    return value


def _string_list(value: JsonValue | None, name: str) -> list[str]:
    """读取委托结果中的必填字符串数组。"""

    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ValueError(f"{name} 必须是非空字符串数组")
    if not value:
        raise ValueError(f"{name} 不能为空")
    return cast(list[str], value)


def _result_ref(result: DelegationResult, reason: str) -> DelegationContextRef:
    """把上游任务结果转换为下游可授权解析的引用。"""

    return DelegationContextRef(
        id=f"result-ref:{result.task_id}",
        kind=DelegationInputKind.DELEGATION_RESULT,
        source_id=result.task_id,
        token_count=max(1, result.usage.output_tokens),
        injection_reason=reason,
    )


def _task_id(parent_run_id: str, role: DelegatedAgentRole) -> str:
    """为父 Run 的单一角色生成稳定任务 ID。"""

    return str(uuid5(NAMESPACE_URL, f"creatoros://delegation/{parent_run_id}/{role.value}"))


def _usage(task: DelegationTask, output: str) -> AgentUsage:
    """为最小确定性执行器记录可核算用量。"""

    return AgentUsage(
        steps=1,
        tool_calls=1,
        input_tokens=task.context_tokens,
        output_tokens=max(1, len(output) // 4),
        elapsed_ms=1,
    )
