"""CreatorOS 确定性后台维护 Scheduler。"""

import time

from sqlalchemy import select

from creatoros.application.memory_lifecycle import MemoryExpirationResult
from creatoros.domain.models import utc_now
from creatoros.infrastructure.database import SessionLocal, WorkspaceModel, init_database
from creatoros.infrastructure.memory_lifecycle import SQLAlchemyMemoryLifecycleStore


def process_memory_expiration_once() -> MemoryExpirationResult:
    """遍历工作空间并确定性过期候选与长期策略记忆。"""

    candidate_count = 0
    memory_count = 0
    at = utc_now()
    with SessionLocal() as session:
        workspace_ids = tuple(session.scalars(select(WorkspaceModel.id)))
        for workspace_id in workspace_ids:
            result = SQLAlchemyMemoryLifecycleStore(session, workspace_id).expire(
                workspace_id,
                at=at,
            )
            candidate_count += result.candidate_count
            memory_count += result.memory_count
    return MemoryExpirationResult(candidate_count, memory_count)


def main() -> None:
    """周期执行不依赖模型的 TTL 维护任务。"""

    init_database()
    while True:
        process_memory_expiration_once()
        time.sleep(60)


if __name__ == "__main__":
    main()
