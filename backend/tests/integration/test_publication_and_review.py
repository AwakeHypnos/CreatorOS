"""发布执行、租户隔离和复盘闭环集成测试。"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from creatoros.application.services import PublicationService
from creatoros.infrastructure.database import (
    StrategyMemoryCandidateModel,
    StrategyMemoryModel,
)
from creatoros.infrastructure.repository import SQLAlchemyRepository


class StubConnector:
    """保证人工交接测试不会访问任何外部平台。"""

    platform = "wechat_official"

    async def verify(self, *, create_draft_probe: bool = False):
        """返回空快照，因为本测试只覆盖人工模式。"""

        return []

    async def create_draft(self, payload):
        """阻止测试误调用真实草稿创建。"""

        raise AssertionError("人工模式不应调用公众号草稿接口")

    async def draft_exists(self, remote_id: str) -> bool:
        """人工模式不执行远端草稿核对。"""

        return False


@pytest.mark.asyncio
async def test_manual_outbox_execution_reaches_handoff(session_factory) -> None:
    """人工发布在批准和排队后必须到达 ManualHandoff。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()
        content = repository.create_content_bundle(
            topic="人工交接",
            canonical_text="平台能力不足时生成诚实的发布包。",
            fact_list=["平台能力不足时不能伪装自动发布。"],
            variants={
                platform: {"title": platform, "body": "正文", "tags": []}
                for platform in ("douyin", "xiaohongshu", "kuaishou", "wechat_official")
            },
            risk_status="passed",
            risk_items=[],
        )
        service = PublicationService(repository, StubConnector())
        plan, _ = service.create_plan(content.id, "douyin", "account-a")
        service.approve(plan.id, "reviewer")
        repository.enqueue_publication(plan.id)

        executed = await service.execute(plan.id)

        assert executed.state == "ManualHandoff"
        assert executed.remote_id is None


def test_repository_rejects_cross_workspace_object(session_factory) -> None:
    """即使使用同一数据库会话，仓储也不能读取其他工作空间对象。"""

    with session_factory() as session:
        first = SQLAlchemyRepository(session, "workspace-a")
        first.ensure_workspace()
        content = first.create_content_bundle(
            topic="租户隔离",
            canonical_text="内容属于工作空间 A。",
            fact_list=[],
            variants={},
            risk_status="passed",
            risk_items=[],
        )
        second = SQLAlchemyRepository(session, "workspace-b")
        second.ensure_workspace()

        with pytest.raises(LookupError):
            second.get_content(content.id)


def test_content_bundle_replay_is_idempotent_and_rejects_drift(session_factory) -> None:
    """持久化步骤重放应复用同一内容，并拒绝相同 ID 的不同载荷。"""

    payload = {
        "topic": "可恢复持久化",
        "canonical_text": "内容副作用必须按 Run 幂等。",
        "fact_list": ["Worker 可能在提交后中断。"],
        "variants": {"douyin": {"title": "可恢复", "body": "正文", "tags": ["Runtime"]}},
        "risk_status": "passed",
        "risk_items": [],
    }
    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()

        first = repository.create_content_bundle(**payload, content_id="content-run-1")
        replayed = repository.create_content_bundle(**payload, content_id="content-run-1")

        assert replayed.id == first.id
        assert len(repository.list_variants(first.id)) == 1
        with pytest.raises(ValueError, match="不同内容"):
            repository.create_content_bundle(
                **{**payload, "canonical_text": "漂移后的不同正文"},
                content_id="content-run-1",
            )


def test_metric_review_and_memory_confirmation(client) -> None:
    """复盘先表达样本局限，策略记忆只有用户确认后生效。"""

    base = {
        "account_id": "account-a",
        "platform": "douyin",
        "metric_name": "engagement_count",
        "source_type": "user_import",
        "observed_at": datetime.now(UTC).isoformat(),
    }
    for content_id, value in (("history-1", 8), ("history-2", 12), ("current", 16)):
        response = client.post(
            "/api/v1/imports/metrics",
            json={
                **base,
                "content_id": content_id,
                "metric_value": value,
                "source_id": f"manual://{content_id}",
            },
        )
        assert response.status_code == 200

    review = client.post(
        "/api/v1/analytics/content/current/review",
        json={"metric_name": "engagement_count"},
    )
    assert review.status_code == 200
    assert review.json()["baseline_median"] == 10
    assert review.json()["sample_size"] == 2
    assert "不能据此判断因果" in review.json()["evidence_limit"]

    memory = client.post(
        "/api/v1/strategy-memories",
        json={
            "content": review.json()["next_experiment"],
            "evidence_ids": review.json()["evidence_ids"],
        },
    )
    assert memory.json()["confirmed"] is False
    assert memory.json()["status"] == "proposed"

    confirmed = client.post(
        f"/api/v1/strategy-memories/{memory.json()['id']}/decision",
        json={"confirmed": True},
    )
    assert confirmed.json()["confirmed"] is True
    assert confirmed.json()["status"] == "active"
    assert confirmed.json()["source_candidate_ids"] == [memory.json()["id"]]

    revoked = client.post(
        f"/api/v1/strategy-memories/{memory.json()['id']}/decision",
        json={"confirmed": False},
    )
    assert revoked.json()["status"] == "revoked"
    assert revoked.json()["revoked"] is True


def test_memory_candidate_and_long_term_memory_use_separate_tables(session_factory) -> None:
    """模型候选在人工确认前不得出现在长期策略记忆表。"""

    with session_factory() as session:
        repository = SQLAlchemyRepository(session, "workspace-a")
        repository.ensure_workspace()

        candidate = repository.create_strategy_memory("验证晚间发布窗口", ["metric-1"])

        assert session.scalar(select(func.count()).select_from(StrategyMemoryCandidateModel)) == 1
        assert session.scalar(select(func.count()).select_from(StrategyMemoryModel)) == 0

        memory = repository.set_strategy_memory(candidate.id, True)

        assert isinstance(memory, StrategyMemoryModel)
        assert session.scalar(select(func.count()).select_from(StrategyMemoryModel)) == 1
        assert memory.source_candidate_ids == [candidate.id]


def test_csv_evidence_import_tracks_batch(client) -> None:
    """CSV 批量导入必须生成批次 ID 并保留每行来源。"""

    csv_content = (
        "title,content,source_id,observed_at,confidence\n"
        "证据一,事实一,manual://one,2026-08-28T10:00:00+08:00,high\n"
        "证据二,事实二,manual://two,2026-08-28T11:00:00+08:00,medium\n"
    )
    response = client.post(
        "/api/v1/imports/evidence-file",
        files={"file": ("evidence.csv", csv_content, "text/csv")},
    )

    assert response.status_code == 200, response.text
    assert response.json()["count"] == 2
    assert response.json()["batch_id"]


def test_wechat_without_credentials_stays_conditional(client) -> None:
    """当前无凭证环境下，公众号核验不能产生 verified。"""

    response = client.post(
        "/api/v1/connections/wechat_official/verify",
        json={"create_draft_probe": False, "confirm_external_write": False},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "conditional"
    assert all(item["support"] != "verified" for item in response.json()["capabilities"])
