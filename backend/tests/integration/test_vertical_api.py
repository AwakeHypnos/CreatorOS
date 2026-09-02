"""首个纵向 MVP 的 API 集成测试。"""

from datetime import UTC, datetime


def test_fixture_vertical_flow_to_manual_handoff(client) -> None:
    """画像、证据、四稿、审批和人工交接必须连续可运行。"""

    profile = client.post(
        "/api/v1/profiles",
        json={
            "goals": "帮助工程师理解 AI 应用工程",
            "skills": ["后端工程"],
            "resources": ["CreatorOS 开发日志"],
            "audience": "正在转型 AI 应用工程的开发者",
            "weekly_hours": 8,
        },
    )
    assert profile.status_code == 200

    evidence = client.post(
        "/api/v1/imports/evidence",
        json={
            "title": "AI 工作流需要确定性发布边界",
            "content": "Agent 只创建计划，发布由确定性应用服务执行。",
            "source_type": "user_import",
            "source_id": "docs/architecture/CreatorOS-代码架构设计.md",
            "observed_at": datetime.now(UTC).isoformat(),
            "confidence": "high",
        },
    )
    assert evidence.status_code == 200

    run = client.post("/api/v1/ai/workflows/vertical-mvp")
    assert run.status_code == 200, run.text
    run_payload = run.json()
    assert run_payload["risk_review"]["status"] == "passed"

    trace = client.get(f"/api/v1/agent-runs/{run_payload['run_id']}/trace")
    assert trace.status_code == 200
    trace_payload = trace.json()
    assert trace_payload["run"]["checkpoint_version"] == 4
    assert trace_payload["run"]["usage"]["steps"] == 4
    assert [item["tool_name"] for item in trace_payload["tool_calls"]] == [
        "context.jit_retrieve",
        "llm.generate_content",
    ]
    context_call = trace_payload["tool_calls"][0]
    assert context_call["result"]["selected_item_ids"] == [evidence.json()["id"]]
    assert context_call["result"]["embedding_provider"] == "none"
    assert (
        trace_payload["run"]["state_data"]["context_trace"][0]["injection_reason"]
        == "jit_retrieval"
    )
    assert trace_payload["run"]["state_data"]["context_trace"][0]["token_count"] > 0
    assert trace_payload["artifacts"][0]["name"] == "vertical-mvp-content"

    legacy_run = client.get(f"/api/v1/ai/runs/{run_payload['run_id']}")
    assert legacy_run.status_code == 200
    assert legacy_run.json()["status"] == "succeeded"

    content_id = run_payload["content_item_id"]
    content = client.get(f"/api/v1/content-items/{content_id}")
    assert content.status_code == 200
    assert {item["platform"] for item in content.json()["variants"]} == {
        "douyin",
        "xiaohongshu",
        "kuaishou",
        "wechat_official",
    }

    plan = client.post(
        "/api/v1/publication-plans",
        json={"content_item_id": content_id, "platform": "xiaohongshu"},
    )
    assert plan.status_code == 200
    assert plan.json()["mode"] == "manual"

    duplicate = client.post(
        "/api/v1/publication-plans",
        json={"content_item_id": content_id, "platform": "xiaohongshu"},
    )
    assert duplicate.json()["created"] is False
    assert duplicate.json()["id"] == plan.json()["id"]

    approved = client.post(
        f"/api/v1/publication-plans/{plan.json()['id']}/approve",
        json={"actor_id": "reviewer"},
    )
    assert approved.json()["state"] == "Ready"

    queued = client.post(f"/api/v1/publication-plans/{plan.json()['id']}/execute")
    assert queued.status_code == 202
    assert queued.json()["state"] == "Submitting"


def test_content_edit_invalidates_approval_and_rechecks_risk(client) -> None:
    """内容修改必须产生新版本，并使风险与批准重新计算。"""

    client.post(
        "/api/v1/profiles",
        json={
            "goals": "持续输出工程实践",
            "skills": ["Python"],
            "resources": [],
            "audience": "软件工程师",
            "weekly_hours": 5,
        },
    )
    client.post(
        "/api/v1/imports/evidence",
        json={
            "title": "可靠发布",
            "content": "发布超时后需要先核对状态。",
            "source_type": "fixture",
            "source_id": "fixture://publication",
            "observed_at": datetime.now(UTC).isoformat(),
        },
    )
    run = client.post("/api/v1/ai/workflows/vertical-mvp").json()
    content_id = run["content_item_id"]

    edited = client.post(
        f"/api/v1/content-items/{content_id}/versions",
        json={"canonical_text": "这个方法能提升 100%", "locked_sections": ["结论"]},
    )

    assert edited.status_code == 200
    assert edited.json()["current_version"] == 2
    assert edited.json()["approved_version"] is None
    assert edited.json()["risk_status"] == "blocked"
    blocked = client.post(
        "/api/v1/publication-plans",
        json={"content_item_id": content_id, "platform": "douyin"},
    )
    assert blocked.status_code == 422


def test_user_import_cannot_claim_official_api(client) -> None:
    """普通导入接口必须拒绝伪造 official_api 来源。"""

    response = client.post(
        "/api/v1/imports/evidence",
        json={
            "title": "伪造来源",
            "content": "不应写入",
            "source_type": "official_api",
            "source_id": "manual",
            "observed_at": datetime.now(UTC).isoformat(),
        },
    )

    assert response.status_code == 422


def test_vertical_workflow_idempotency_key_reuses_agent_run(client) -> None:
    """重复提交同一幂等键应返回同一 Run 和内容，不追加 Trace。"""

    client.post(
        "/api/v1/profiles",
        json={
            "goals": "验证 Runtime 幂等恢复",
            "skills": ["Python"],
            "resources": ["测试记录"],
            "audience": "工程师",
            "weekly_hours": 6,
        },
    )
    client.post(
        "/api/v1/imports/evidence",
        json={
            "title": "幂等执行",
            "content": "相同请求不能重复创建内容。",
            "source_type": "fixture",
            "source_id": "fixture://idempotency",
            "observed_at": datetime.now(UTC).isoformat(),
        },
    )
    headers = {"Idempotency-Key": "vertical-workflow-1"}

    first = client.post("/api/v1/ai/workflows/vertical-mvp", headers=headers)
    first_trace = client.get(f"/api/v1/agent-runs/{first.json()['run_id']}/trace").json()
    replay = client.post("/api/v1/ai/workflows/vertical-mvp", headers=headers)
    replay_trace = client.get(f"/api/v1/agent-runs/{replay.json()['run_id']}/trace").json()

    assert first.status_code == 200
    assert replay.status_code == 200
    assert replay.json()["run_id"] == first.json()["run_id"]
    assert replay.json()["content_item_id"] == first.json()["content_item_id"]
    assert len(replay_trace["events"]) == len(first_trace["events"])
    assert len(client.get("/api/v1/agent-runs").json()) == 1


def test_vertical_workflow_rejects_missing_inputs_without_creating_run(client) -> None:
    """缺少画像或证据时应保持原 422 契约，且不留下空 Run。"""

    response = client.post("/api/v1/ai/workflows/vertical-mvp")

    assert response.status_code == 422
    assert client.get("/api/v1/agent-runs").json() == []
