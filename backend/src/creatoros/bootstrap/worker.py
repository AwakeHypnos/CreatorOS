"""处理 Outbox 外部副作用的 Worker 入口。"""

import asyncio
import time
from typing import cast

from creatoros.application.memory_lifecycle import (
    MemoryExtractionInput,
    MemoryLifecycleService,
)
from creatoros.application.services import PublicationService
from creatoros.config import get_settings
from creatoros.domain.agent_runtime import AgentState
from creatoros.infrastructure.agent_runtime_repository import SQLAlchemyAgentRuntimeStore
from creatoros.infrastructure.database import SessionLocal, init_database
from creatoros.infrastructure.memory_lifecycle import SQLAlchemyMemoryLifecycleStore
from creatoros.infrastructure.memory_processors import (
    DeterministicMemoryExtractor,
    ExactMemoryMerger,
)
from creatoros.infrastructure.repository import SQLAlchemyRepository
from creatoros.infrastructure.wechat import WeChatOfficialConnector


async def process_outbox_once() -> int:
    """消费一批 Outbox 事件，未完成事件保留给下一次重放。"""

    settings = get_settings()
    processed = 0
    with SessionLocal() as session:
        probe = SQLAlchemyRepository(session, "demo-workspace")
        events = probe.claim_outbox_events()
        for event in events:
            repository = SQLAlchemyRepository(session, event.workspace_id)
            if event.event_type == "memory.extract":
                try:
                    await _extract_memory_candidates(repository, event.payload_json)
                except Exception:
                    session.rollback()
                    continue
                repository.mark_outbox_processed(event)
                processed += 1
                continue
            if event.event_type != "publication.execute":
                repository.mark_outbox_processed(event)
                processed += 1
                continue
            service = PublicationService(repository, WeChatOfficialConnector(settings))
            try:
                await service.execute(str(event.payload_json["publication_plan_id"]))
            except Exception:
                session.rollback()
                continue
            repository.mark_outbox_processed(event)
            processed += 1
    return processed


async def _extract_memory_candidates(
    repository: SQLAlchemyRepository,
    payload: dict[str, object],
) -> None:
    """从已完成 Agent checkpoint 提取并合并不可注入的记忆候选。"""

    run_id = payload.get("run_id")
    thread_id = payload.get("thread_id")
    if not isinstance(run_id, str) or not isinstance(thread_id, str):
        raise ValueError("memory.extract Outbox 缺少 run_id 或 thread_id")
    runtime_store = SQLAlchemyAgentRuntimeStore(
        repository.session,
        repository.workspace_id,
    )
    state = runtime_store.load_state(run_id)
    if state.thread_id != thread_id:
        raise ValueError("Outbox thread_id 与 Agent checkpoint 不一致")
    extraction_input = _memory_extraction_input(repository.workspace_id, state)
    lifecycle = MemoryLifecycleService(
        SQLAlchemyMemoryLifecycleStore(
            repository.session,
            repository.workspace_id,
        ),
        DeterministicMemoryExtractor(),
        ExactMemoryMerger(),
    )
    await lifecycle.extract_candidates(extraction_input)
    await lifecycle.merge_pending(
        repository.workspace_id,
        merged_at=state.updated_at,
    )


def _memory_extraction_input(
    workspace_id: str,
    state: AgentState,
) -> MemoryExtractionInput:
    """只从最终证据契约读取建议和证据 ID，不复制整个线程上下文。"""

    contract = state.output_data.get("evidence_contract")
    if not isinstance(contract, dict):
        raise ValueError("Agent 输出缺少 evidence_contract")
    actions = contract.get("recommended_actions")
    evidence_ids = contract.get("evidence_ids")
    if not isinstance(actions, list) or not all(
        isinstance(item, str) and item.strip() for item in actions
    ):
        raise ValueError("evidence_contract 缺少 recommended_actions")
    if not isinstance(evidence_ids, list) or not all(
        isinstance(item, str) and item.strip() for item in evidence_ids
    ):
        raise ValueError("evidence_contract 缺少 evidence_ids")
    return MemoryExtractionInput(
        workspace_id=workspace_id,
        source_thread_id=state.thread_id,
        source_run_id=state.run_id,
        conclusions=tuple(cast(list[str], actions)),
        evidence_ids=tuple(cast(list[str], evidence_ids)),
        extracted_at=state.updated_at,
    )


def main() -> None:
    """持续轮询 Outbox，避免 API 进程直接执行外部副作用。"""

    init_database()
    while True:
        asyncio.run(process_outbox_once())
        time.sleep(2)


if __name__ == "__main__":
    main()
