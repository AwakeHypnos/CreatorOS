"""处理 Outbox 外部副作用的 Worker 入口。"""

import asyncio
import time

from creatoros.application.services import PublicationService
from creatoros.config import get_settings
from creatoros.infrastructure.database import SessionLocal, init_database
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


def main() -> None:
    """持续轮询 Outbox，避免 API 进程直接执行外部副作用。"""

    init_database()
    while True:
        asyncio.run(process_outbox_once())
        time.sleep(2)


if __name__ == "__main__":
    main()
