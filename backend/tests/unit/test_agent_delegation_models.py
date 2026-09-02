"""受控子 Agent 任务委托领域契约测试。"""

from datetime import UTC, datetime, timedelta

import pytest

from creatoros.domain.agent_delegation import (
    DelegatedAgentRole,
    DelegationContextRef,
    DelegationInputKind,
    DelegationPolicy,
    DelegationResult,
    DelegationStatus,
    DelegationTask,
)
from creatoros.domain.agent_runtime import AgentBudget, AgentUsage

NOW = datetime(2026, 9, 3, 8, 0, tzinfo=UTC)


def _ref(
    ref_id: str = "evidence-ref-1",
    kind: DelegationInputKind = DelegationInputKind.EVIDENCE,
    token_count: int = 120,
) -> DelegationContextRef:
    """创建只携带授权引用的委托输入。"""

    return DelegationContextRef(
        id=ref_id,
        kind=kind,
        source_id="evidence-1",
        token_count=token_count,
        injection_reason="研究任务需要核验事实",
    )


def _task(**overrides) -> DelegationTask:
    """创建研究子 Agent 的最小委托信封。"""

    values = {
        "id": "task-1",
        "workspace_id": "workspace-a",
        "parent_run_id": "run-parent",
        "parent_step_id": "delegate_research",
        "role": DelegatedAgentRole.RESEARCHER,
        "objective": "核验主题相关证据并输出研究摘要",
        "input_refs": (_ref(),),
        "output_schema": "creatoros.research-brief.v1",
        "allowed_tools": ("context.search", "evidence.read"),
        "budget": AgentBudget(
            max_steps=4,
            max_tool_calls=6,
            max_input_tokens=4_000,
            max_output_tokens=1_000,
            max_elapsed_seconds=60,
            max_cost_usd=1,
        ),
        "created_at": NOW,
        "updated_at": NOW,
        "deadline_at": NOW + timedelta(minutes=2),
    }
    values.update(overrides)
    return DelegationTask(**values)


def _policy() -> DelegationPolicy:
    """创建研究角色的引用、工具和预算白名单。"""

    return DelegationPolicy(
        role=DelegatedAgentRole.RESEARCHER,
        allowed_input_kinds=frozenset(
            {
                DelegationInputKind.USER_BRIEF,
                DelegationInputKind.EVIDENCE,
                DelegationInputKind.CONTEXT_ITEM,
            }
        ),
        allowed_tools=frozenset({"context.search", "evidence.read"}),
        max_input_refs=8,
        max_context_tokens=8_000,
        max_budget=AgentBudget(
            max_steps=6,
            max_tool_calls=10,
            max_input_tokens=8_000,
            max_output_tokens=2_000,
            max_elapsed_seconds=120,
            max_cost_usd=2,
        ),
    )


def test_context_reference_cannot_embed_parent_thread_content() -> None:
    """委托输入只包含引用坐标，不应出现父线程正文或状态字典。"""

    context_ref = _ref()

    assert not hasattr(context_ref, "content")
    assert not hasattr(context_ref, "state_data")
    assert context_ref.token_count == 120


def test_policy_accepts_scoped_research_task() -> None:
    """角色、引用、工具和预算均在白名单内时允许委托。"""

    task = _task()

    _policy().validate(task)

    assert task.context_tokens == 120
    assert task.status is DelegationStatus.REQUESTED


@pytest.mark.parametrize(
    ("task", "message"),
    [
        (
            _task(input_refs=(_ref(kind=DelegationInputKind.STRATEGY_MEMORY),)),
            "无权读取",
        ),
        (_task(allowed_tools=("publication.execute",)), "无权调用"),
        (
            _task(input_refs=(_ref(token_count=8_001),)),
            "Token 超过",
        ),
        (
            _task(
                budget=AgentBudget(
                    max_steps=7,
                    max_tool_calls=6,
                    max_input_tokens=4_000,
                    max_output_tokens=1_000,
                    max_elapsed_seconds=60,
                    max_cost_usd=1,
                )
            ),
            "max_steps",
        ),
    ],
)
def test_policy_rejects_reference_tool_token_or_budget_escalation(
    task: DelegationTask,
    message: str,
) -> None:
    """子 Agent 不得通过信封扩大读取、工具或预算权限。"""

    with pytest.raises(ValueError, match=message):
        _policy().validate(task)


def test_task_state_machine_rejects_skipped_or_terminal_transitions() -> None:
    """任务必须先运行再终止，终止后不得再次执行。"""

    task = _task()
    with pytest.raises(ValueError, match="不允许"):
        task.transition(DelegationStatus.SUCCEEDED, at=NOW + timedelta(seconds=1))

    running = task.transition(DelegationStatus.RUNNING, at=NOW + timedelta(seconds=1))
    succeeded = running.transition(
        DelegationStatus.SUCCEEDED,
        at=NOW + timedelta(seconds=2),
    )

    assert succeeded.status is DelegationStatus.SUCCEEDED
    with pytest.raises(ValueError, match="不允许"):
        succeeded.transition(DelegationStatus.RUNNING, at=NOW + timedelta(seconds=3))


def test_failed_transition_and_result_keep_traceable_facts() -> None:
    """失败必须记录错误，成功结果必须返回引用与实际用量。"""

    running = _task().transition(
        DelegationStatus.RUNNING,
        at=NOW + timedelta(seconds=1),
    )
    with pytest.raises(ValueError, match="last_error"):
        running.transition(DelegationStatus.FAILED, at=NOW + timedelta(seconds=2))
    failed = running.transition(
        DelegationStatus.FAILED,
        at=NOW + timedelta(seconds=2),
        last_error="证据读取超时",
    )
    result = DelegationResult(
        task_id="task-2",
        output_schema="creatoros.research-brief.v1",
        artifact_ids=("artifact-research",),
        evidence_ids=("evidence-1",),
        summary="完成受控研究摘要",
        usage=AgentUsage(steps=2, tool_calls=1, input_tokens=300, output_tokens=80),
        completed_at=NOW + timedelta(seconds=3),
    )

    assert failed.last_error == "证据读取超时"
    assert result.artifact_ids == ("artifact-research",)
