"""纵向 MVP 在可恢复 Runtime 上的崩溃恢复测试。"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from creatoros.application.vertical_mvp_workflow import VerticalMVPAgentService
from creatoros.infrastructure.agent_runtime_repository import SQLAlchemyAgentRuntimeStore
from creatoros.infrastructure.database import ContentItemModel
from creatoros.infrastructure.llm import FixtureLLMAdapter
from creatoros.infrastructure.repository import SQLAlchemyRepository


class WorkerCrash(BaseException):
    """模拟内容事务提交后、checkpoint 写入前的进程中断。"""


@pytest.mark.asyncio
async def test_persist_step_recovers_without_duplicate_content(session_factory) -> None:
    """持久化步骤崩溃后应从版本 2 恢复，并复用已提交内容。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        repository.save_profile(
            {
                "goals": "验证内容持久化恢复",
                "skills": ["Python"],
                "resources": ["故障记录"],
                "audience": "工程师",
                "weekly_hours": 6,
            }
        )
        repository.add_evidence(
            {
                "title": "Worker 崩溃恢复",
                "content": "内容提交后仍可能在 checkpoint 前中断。",
                "source_type": "fixture",
                "source_id": "fixture://worker-crash",
                "observed_at": datetime.now(UTC),
                "confidence": "high",
            }
        )
        store = SQLAlchemyAgentRuntimeStore(session, repository.workspace_id)
        service = VerticalMVPAgentService(repository, FixtureLLMAdapter(), store)
        original_create = repository.create_content_bundle
        crashed = False

        # 第一次内容提交成功后模拟进程消失，Runtime 无机会保存第三个 checkpoint。
        def crash_after_commit(*args, **kwargs):
            """只在首次业务事务提交后抛出不可捕获的 Worker 中断。"""

            nonlocal crashed
            content = original_create(*args, **kwargs)
            if not crashed:
                crashed = True
                raise WorkerCrash("模拟 Worker 中断")
            return content

        repository.create_content_bundle = crash_after_commit
        with pytest.raises(WorkerCrash, match="Worker 中断"):
            await service.run(idempotency_key="crash-after-content-commit")

        interrupted = store.list_states()[0]
        assert interrupted.checkpoint_version == 2
        assert interrupted.next_step == "persist_content"
        assert session.scalar(select(func.count()).select_from(ContentItemModel)) == 1

        repository.create_content_bundle = original_create
        recovered = await service.run(idempotency_key="crash-after-content-commit")
        final_state = store.load_state(recovered["run_id"])

        assert final_state.status.value == "succeeded"
        assert final_state.checkpoint_version == 3
        assert session.scalar(select(func.count()).select_from(ContentItemModel)) == 1
        assert len(store.list_artifacts(final_state.run_id)) == 1
