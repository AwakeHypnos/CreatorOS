"""受控子 Agent 委托执行服务测试。"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from creatoros.application.agent_delegation import (
    DelegationBudgetExceededError,
    ResolvedDelegationInput,
    TaskDelegationService,
)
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

NOW = datetime(2026, 9, 3, 9, 0, tzinfo=UTC)


class FixtureDelegationStore:
    """在内存中模拟可重放任务和结果存储。"""

    def __init__(self) -> None:
        """初始化任务、结果和保存记录。"""

        self.tasks: dict[str, DelegationTask] = {}
        self.results: dict[str, DelegationResult] = {}
        self.saved_statuses: list[DelegationStatus] = []

    def create(self, task: DelegationTask) -> DelegationTask:
        """幂等创建或返回当前任务。"""

        self.tasks.setdefault(task.id, task)
        return self.tasks[task.id]

    def save_task(self, task: DelegationTask) -> None:
        """保存任务状态。"""

        self.tasks[task.id] = task
        self.saved_statuses.append(task.status)

    def complete(self, task: DelegationTask, result: DelegationResult) -> None:
        """同时保存成功任务和结果。"""

        self.tasks[task.id] = task
        self.results[task.id] = result
        self.saved_statuses.append(task.status)

    def load_result(self, task_id: str) -> DelegationResult | None:
        """返回已保存结果。"""

        return self.results.get(task_id)


class FixtureResolver:
    """只按单条引用返回受控载荷并记录调用。"""

    def __init__(self, *, replace_id: bool = False) -> None:
        """可选模拟解析器替换引用 ID。"""

        self.replace_id = replace_id
        self.calls: list[str] = []

    def resolve(
        self,
        workspace_id: str,
        context_ref: DelegationContextRef,
    ) -> ResolvedDelegationInput:
        """解析单条引用，不接收父线程状态。"""

        self.calls.append(context_ref.id)
        return ResolvedDelegationInput(
            ref_id="replaced" if self.replace_id else context_ref.id,
            kind=context_ref.kind,
            payload={"workspace_id": workspace_id, "source_id": context_ref.source_id},
        )


class FixtureExecutor:
    """为单一角色返回固定用量或抛出指定异常。"""

    def __init__(
        self,
        role: DelegatedAgentRole,
        *,
        usage: AgentUsage | None = None,
        error: Exception | None = None,
    ) -> None:
        """保存角色、用量和可选错误。"""

        self.role = role
        self.usage = usage or AgentUsage(steps=1, tool_calls=1, input_tokens=100)
        self.error = error
        self.calls = 0
        self.last_inputs: tuple[ResolvedDelegationInput, ...] = ()

    async def execute(
        self,
        task: DelegationTask,
        inputs: tuple[ResolvedDelegationInput, ...],
    ) -> DelegationResult:
        """记录显式输入并返回角色结果。"""

        self.calls += 1
        self.last_inputs = inputs
        if self.error is not None:
            raise self.error
        return DelegationResult(
            task_id=task.id,
            output_schema=task.output_schema,
            artifact_ids=(f"artifact-{task.role.value}",),
            evidence_ids=(),
            summary=f"{task.role.value} completed",
            usage=self.usage,
            completed_at=NOW + timedelta(seconds=2),
        )


def _task() -> DelegationTask:
    """创建研究角色委托。"""

    return DelegationTask(
        id="task-research",
        workspace_id="workspace-a",
        parent_run_id="run-parent",
        parent_step_id="delegate_research",
        role=DelegatedAgentRole.RESEARCHER,
        objective="生成可引用研究摘要",
        input_refs=(
            DelegationContextRef(
                id="evidence-ref",
                kind=DelegationInputKind.EVIDENCE,
                source_id="evidence-1",
                token_count=100,
                injection_reason="研究需要事实证据",
            ),
        ),
        output_schema="creatoros.research-brief.v1",
        allowed_tools=("evidence.read",),
        budget=AgentBudget(
            max_steps=3,
            max_tool_calls=3,
            max_input_tokens=500,
            max_output_tokens=500,
            max_elapsed_seconds=30,
            max_cost_usd=1,
        ),
        created_at=NOW,
        updated_at=NOW,
        deadline_at=NOW + timedelta(seconds=10),
    )


def _policy() -> DelegationPolicy:
    """创建研究角色策略。"""

    return DelegationPolicy(
        role=DelegatedAgentRole.RESEARCHER,
        allowed_input_kinds=frozenset({DelegationInputKind.EVIDENCE}),
        allowed_tools=frozenset({"evidence.read"}),
        max_input_refs=2,
        max_context_tokens=500,
        max_budget=_task().budget,
    )


def _service(
    store: FixtureDelegationStore,
    resolver: FixtureResolver,
    researcher: FixtureExecutor,
) -> TaskDelegationService:
    """组装包含三个角色执行器的委托服务。"""

    executors = {
        DelegatedAgentRole.RESEARCHER: researcher,
        DelegatedAgentRole.CREATOR: FixtureExecutor(DelegatedAgentRole.CREATOR),
        DelegatedAgentRole.REVIEWER: FixtureExecutor(DelegatedAgentRole.REVIEWER),
    }
    return TaskDelegationService(
        store,
        resolver,
        executors,
        now=lambda: NOW + timedelta(seconds=1),
    )


@pytest.mark.asyncio
async def test_service_resolves_only_explicit_refs_and_replays_result() -> None:
    """成功任务只解析信封引用，重放时直接复用持久化结果。"""

    store = FixtureDelegationStore()
    resolver = FixtureResolver()
    researcher = FixtureExecutor(DelegatedAgentRole.RESEARCHER)
    service = _service(store, resolver, researcher)

    first = await service.execute(_task(), _policy())
    replay = await service.execute(_task(), _policy())

    assert first == replay
    assert resolver.calls == ["evidence-ref"]
    assert researcher.calls == 1
    assert researcher.last_inputs[0].payload == {
        "workspace_id": "workspace-a",
        "source_id": "evidence-1",
    }
    assert store.tasks[_task().id].status is DelegationStatus.SUCCEEDED


@pytest.mark.asyncio
async def test_policy_failure_happens_before_task_is_persisted() -> None:
    """工具越权必须在创建任务前失败。"""

    store = FixtureDelegationStore()
    service = _service(
        store,
        FixtureResolver(),
        FixtureExecutor(DelegatedAgentRole.RESEARCHER),
    )
    invalid = replace(_task(), allowed_tools=("publication.execute",))

    with pytest.raises(ValueError, match="无权调用"):
        await service.execute(invalid, _policy())

    assert store.tasks == {}


@pytest.mark.asyncio
async def test_resolver_mismatch_marks_task_failed() -> None:
    """解析器替换引用时任务必须失败并保存错误类型。"""

    store = FixtureDelegationStore()
    service = _service(
        store,
        FixtureResolver(replace_id=True),
        FixtureExecutor(DelegatedAgentRole.RESEARCHER),
    )

    with pytest.raises(ValueError, match="引用不一致"):
        await service.execute(_task(), _policy())

    assert store.tasks[_task().id].status is DelegationStatus.FAILED
    assert store.tasks[_task().id].last_error == "ValueError"


@pytest.mark.asyncio
async def test_timeout_marks_independent_task_terminal() -> None:
    """子 Agent 超时只终止委托任务，不改写父线程状态。"""

    store = FixtureDelegationStore()
    service = _service(
        store,
        FixtureResolver(),
        FixtureExecutor(DelegatedAgentRole.RESEARCHER, error=TimeoutError("timeout")),
    )

    with pytest.raises(TimeoutError):
        await service.execute(_task(), _policy())

    assert store.tasks[_task().id].status is DelegationStatus.TIMED_OUT


@pytest.mark.asyncio
async def test_usage_overrun_marks_budget_exceeded() -> None:
    """实际用量超过独立预算时不得保存成功结果。"""

    store = FixtureDelegationStore()
    service = _service(
        store,
        FixtureResolver(),
        FixtureExecutor(
            DelegatedAgentRole.RESEARCHER,
            usage=AgentUsage(steps=4, tool_calls=1, input_tokens=100),
        ),
    )

    with pytest.raises(DelegationBudgetExceededError, match="steps"):
        await service.execute(_task(), _policy())

    assert store.tasks[_task().id].status is DelegationStatus.BUDGET_EXCEEDED
    assert store.results == {}
