"""CreatorOS 纵向 MVP HTTP 路由。"""

import csv
import io
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile, status
from python_calamine import CalamineWorkbook
from sqlalchemy.orm import Session

from creatoros.application.account_intelligence import AccountIntelligenceService
from creatoros.application.ports import AccountIntelligenceSource, LLMPort
from creatoros.application.services import (
    PublicationService,
    RiskService,
)
from creatoros.application.vertical_mvp_workflow import VerticalMVPAgentService
from creatoros.config import Settings, get_settings
from creatoros.domain.agent_runtime import AgentEvent, AgentState, Artifact, ToolCall
from creatoros.domain.models import DataSourceType, PublicationState, utc_now
from creatoros.infrastructure.account_intelligence import build_account_intelligence_sources
from creatoros.infrastructure.agent_runtime_repository import SQLAlchemyAgentRuntimeStore
from creatoros.infrastructure.database import StrategyMemoryCandidateModel, get_session
from creatoros.infrastructure.llm import FixtureLLMAdapter, OpenAICompatibleLLMAdapter
from creatoros.infrastructure.repository import SQLAlchemyRepository
from creatoros.infrastructure.wechat import WeChatOfficialConnector
from creatoros.presentation.schemas import (
    AccountIntelligenceLookupInput,
    ApprovalInput,
    CapabilityVerificationInput,
    ContentEditInput,
    EvidenceInput,
    ManualPublicationResultInput,
    MetricInput,
    ProfileInput,
    PublicationPlanInput,
    ReviewInput,
    StrategyMemoryDecision,
    StrategyMemoryInput,
)

router = APIRouter(prefix="/api/v1")


PLATFORM_CATALOG: dict[str, list[dict[str, Any]]] = {
    "douyin": [
        {"capability": "ACCOUNT_PROFILE_READ", "support": "conditional"},
        {"capability": "MANUAL_EXPORT_IMPORT", "support": "manual"},
    ],
    "xiaohongshu": [
        {"capability": "ACCOUNT_PROFILE_READ", "support": "conditional"},
        {"capability": "MANUAL_EXPORT_IMPORT", "support": "manual"},
    ],
    "kuaishou": [
        {"capability": "OWN_CONTENT_READ", "support": "conditional"},
        {"capability": "IMMEDIATE_PUBLISH", "support": "conditional"},
        {"capability": "MANUAL_EXPORT_IMPORT", "support": "manual"},
    ],
    "wechat_official": [
        {"capability": "OWN_CONTENT_READ", "support": "conditional"},
        {"capability": "CONTENT_METRICS_READ", "support": "conditional"},
        {"capability": "DRAFT_CREATE", "support": "conditional"},
        {"capability": "MANUAL_EXPORT_IMPORT", "support": "manual"},
    ],
}


def require_admin(
    authorization: Annotated[str | None, Header()] = None,
    settings: Settings = Depends(get_settings),
) -> str:
    """在 Staging 强制演示管理员令牌，本地未配置时使用受限开发会话。"""

    if settings.demo_admin_token:
        expected = f"Bearer {settings.demo_admin_token}"
        if authorization != expected:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未授权")
    return "demo-admin"


def get_repository(
    session: Session = Depends(get_session),
    workspace_id: Annotated[str, Header(alias="X-Workspace-Id")] = "demo-workspace",
) -> SQLAlchemyRepository:
    """将服务端确定的租户上下文注入仓储。"""

    repository = SQLAlchemyRepository(session, workspace_id)
    repository.ensure_workspace()
    return repository


def get_agent_runtime_store(
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> SQLAlchemyAgentRuntimeStore:
    """基于同一请求会话构建受租户约束的 Runtime 存储。"""

    return SQLAlchemyAgentRuntimeStore(repository.session, repository.workspace_id)


def get_llm(settings: Settings = Depends(get_settings)) -> LLMPort:
    """按配置选择真实 OpenAI 兼容模型或确定性 Fixture。"""

    if settings.llm_provider == "openai":
        if not settings.openai_api_key:
            raise HTTPException(status_code=503, detail="OpenAI 模型密钥未配置")
        return OpenAICompatibleLLMAdapter(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            model=settings.openai_model,
        )
    return FixtureLLMAdapter()


def get_publication_service(
    repository: SQLAlchemyRepository = Depends(get_repository),
    settings: Settings = Depends(get_settings),
) -> PublicationService:
    """构建不向 AI 暴露平台凭证的发布应用服务。"""

    return PublicationService(repository, WeChatOfficialConnector(settings))


def get_account_intelligence_sources(
    settings: Settings = Depends(get_settings),
) -> list[AccountIntelligenceSource]:
    """构建当前环境真实配置的数据 API 与网页来源。"""

    return build_account_intelligence_sources(settings)


def get_account_intelligence_service(
    repository: SQLAlchemyRepository = Depends(get_repository),
    sources: list[AccountIntelligenceSource] = Depends(get_account_intelligence_sources),
) -> AccountIntelligenceService:
    """构建账号情报聚合服务并绑定当前工作空间。"""

    return AccountIntelligenceService(repository, sources)


@router.get("/bootstrap", dependencies=[Depends(require_admin)])
def bootstrap(repository: SQLAlchemyRepository = Depends(get_repository)) -> dict[str, Any]:
    """返回 Web 首屏所需的能力状态和当前工作空间摘要。"""

    profile = repository.get_profile()
    return {
        "workspace_id": repository.workspace_id,
        "profile": _profile_response(profile) if profile else None,
        "evidence_count": len(repository.list_evidence()),
        "platforms": _platform_response(repository),
    }


@router.get("/platforms", dependencies=[Depends(require_admin)])
def list_platforms(
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> list[dict[str, Any]]:
    """列出四个平台的设计基线与当前连接能力。"""

    return _platform_response(repository)


@router.post("/account-intelligence/lookups", dependencies=[Depends(require_admin)])
async def create_account_intelligence_lookup(
    payload: AccountIntelligenceLookupInput,
    service: AccountIntelligenceService = Depends(get_account_intelligence_service),
) -> dict[str, Any]:
    """查询账号公开资料、作品指标与店铺商品，并逐字段记录来源。"""

    snapshot = await service.lookup(payload.platform, payload.query, payload.methods)
    return _account_intelligence_response(snapshot)


@router.get(
    "/account-intelligence/lookups/{snapshot_id}",
    dependencies=[Depends(require_admin)],
)
def get_account_intelligence_lookup(
    snapshot_id: str,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """读取已完成的账号情报快照，避免重复外部请求。"""

    try:
        snapshot = repository.get_account_intelligence_snapshot(snapshot_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _account_intelligence_response(snapshot)


@router.post(
    "/connections/wechat_official/verify",
    dependencies=[Depends(require_admin)],
)
async def verify_wechat(
    payload: CapabilityVerificationInput,
    repository: SQLAlchemyRepository = Depends(get_repository),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """执行公众号真实能力探测，并保存诚实的连接级快照。"""

    connector = WeChatOfficialConnector(settings)
    try:
        snapshots = await connector.verify(create_draft_probe=payload.create_draft_probe)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    connection = repository.get_or_create_connection("wechat_official")
    capabilities = repository.replace_capabilities(connection, snapshots)
    return {
        "connection_id": connection.id,
        "status": connection.status,
        "capabilities": [_capability_response(item) for item in capabilities],
    }


@router.post("/profiles", dependencies=[Depends(require_admin)])
def save_profile(
    payload: ProfileInput,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """保存创作者画像并返回版本号。"""

    return _profile_response(repository.save_profile(payload.model_dump()))


@router.post("/imports/evidence", dependencies=[Depends(require_admin)])
def import_evidence(
    payload: EvidenceInput,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """导入单条有来源、有时间的证据。"""

    evidence = repository.add_evidence(payload.model_dump(mode="python"))
    return _evidence_response(evidence)


@router.post("/imports/evidence-file", dependencies=[Depends(require_admin)])
async def import_evidence_file(
    file: Annotated[UploadFile, File()],
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """从 CSV 或 Excel 批量导入证据，并为整批数据生成血缘 ID。"""

    content = await file.read()
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="导入文件不能超过 5MB")
    try:
        rows = _read_evidence_rows(file.filename or "", content)
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    batch_id = str(uuid4())
    imported = []
    for row in rows:
        payload = EvidenceInput(
            title=str(row["title"]),
            content=str(row["content"]),
            source_type=row.get("source_type", DataSourceType.USER_IMPORT.value),
            source_id=str(row["source_id"]),
            observed_at=datetime.fromisoformat(str(row["observed_at"])),
            confidence=str(row.get("confidence", "medium")),
            raw_batch_id=batch_id,
        )
        imported.append(repository.add_evidence(payload.model_dump(mode="python")))
    return {"batch_id": batch_id, "count": len(imported)}


@router.get("/evidence", dependencies=[Depends(require_admin)])
def list_evidence(
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> list[dict[str, Any]]:
    """返回全部可引用证据和数据血缘。"""

    return [_evidence_response(item) for item in repository.list_evidence()]


@router.post("/ai/workflows/vertical-mvp", dependencies=[Depends(require_admin)])
async def run_vertical_mvp(
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    repository: SQLAlchemyRepository = Depends(get_repository),
    store: SQLAlchemyAgentRuntimeStore = Depends(get_agent_runtime_store),
    llm: LLMPort = Depends(get_llm),
) -> dict[str, Any]:
    """在可恢复 Runtime 上运行或幂等恢复纵向工作流。"""

    try:
        return await VerticalMVPAgentService(repository, llm, store).run(
            idempotency_key=idempotency_key
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/ai/runs/{run_id}", dependencies=[Depends(require_admin)])
def get_ai_run(
    run_id: str,
    repository: SQLAlchemyRepository = Depends(get_repository),
    store: SQLAlchemyAgentRuntimeStore = Depends(get_agent_runtime_store),
) -> dict[str, Any]:
    """兼容读取旧 AI Run 或已迁移的 Agent Run。"""

    try:
        run = repository.get_ai_run(run_id)
    except LookupError:
        try:
            state = store.load_state(run_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        evidence = state.input_data.get("evidence", [])
        evidence_ids = (
            [item.get("id") for item in evidence if isinstance(item, dict)]
            if isinstance(evidence, list)
            else []
        )
        return {
            "id": state.run_id,
            "status": state.status.value,
            "provider": state.input_data.get("provider", "unknown"),
            "workflow_version": state.workflow_version,
            "evidence_ids": evidence_ids,
            "output": state.output_data,
            "cost_usd": state.usage.cost_usd,
            "error_message": state.last_error,
        }
    else:
        return {
            "id": run.id,
            "status": run.status,
            "provider": run.provider,
            "workflow_version": run.workflow_version,
            "evidence_ids": run.evidence_ids,
            "output": run.output_json,
            "cost_usd": run.cost_usd,
            "error_message": run.error_message,
        }


@router.get("/agent-runs", dependencies=[Depends(require_admin)])
def list_agent_runs(
    limit: int = 20,
    store: SQLAlchemyAgentRuntimeStore = Depends(get_agent_runtime_store),
) -> list[dict[str, Any]]:
    """返回当前工作空间最近更新的 Agent Run。"""

    try:
        states = store.list_states(limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return [_agent_state_response(state, include_data=False) for state in states]


@router.get("/agent-runs/{run_id}", dependencies=[Depends(require_admin)])
def get_agent_run(
    run_id: str,
    store: SQLAlchemyAgentRuntimeStore = Depends(get_agent_runtime_store),
) -> dict[str, Any]:
    """返回单个 Agent Run 的当前 checkpoint 状态。"""

    try:
        return _agent_state_response(store.load_state(run_id), include_data=True)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/agent-runs/{run_id}/trace", dependencies=[Depends(require_admin)])
def get_agent_trace(
    run_id: str,
    store: SQLAlchemyAgentRuntimeStore = Depends(get_agent_runtime_store),
) -> dict[str, Any]:
    """返回脱敏后的 checkpoint、事件、Tool 和 Artifact Trace。"""

    try:
        state = store.load_state(run_id)
        events = store.list_events(run_id)
        tool_calls = store.list_tool_calls(run_id)
        artifacts = store.list_artifacts(run_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "run": _agent_state_response(state, include_data=True),
        "events": [_agent_event_response(event) for event in events],
        "tool_calls": [_tool_call_response(item) for item in tool_calls],
        "artifacts": [_artifact_response(item) for item in artifacts],
    }


@router.post("/agent-runs/{run_id}/cancel", dependencies=[Depends(require_admin)])
def cancel_agent_run(
    run_id: str,
    store: SQLAlchemyAgentRuntimeStore = Depends(get_agent_runtime_store),
) -> dict[str, Any]:
    """记录取消请求；Runtime 在下一步骤边界确定性处理。"""

    try:
        store.request_cancel(run_id, utc_now())
        return _agent_state_response(store.load_state(run_id), include_data=False)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/content-items/{content_id}", dependencies=[Depends(require_admin)])
def get_content_item(
    content_id: str,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """返回内容母版、当前版本、变体和审核状态。"""

    try:
        return _content_response(repository, content_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/content-items/{content_id}/versions", dependencies=[Depends(require_admin)])
def edit_content_item(
    content_id: str,
    payload: ContentEditInput,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """创建新母版版本，并重新执行风险检查和批准失效。"""

    evidence = repository.list_evidence()
    risk = RiskService().review(payload.canonical_text, [item.content for item in evidence])
    try:
        repository.edit_content(
            content_id,
            payload.canonical_text,
            payload.locked_sections,
            risk["status"],
            risk["items"],
        )
        return _content_response(repository, content_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/publication-plans", dependencies=[Depends(require_admin)])
def create_publication_plan(
    payload: PublicationPlanInput,
    service: PublicationService = Depends(get_publication_service),
) -> dict[str, Any]:
    """创建幂等发布计划，并诚实选择官方草稿或人工交接。"""

    try:
        plan, created = service.create_plan(
            payload.content_item_id,
            payload.platform,
            payload.account_id,
        )
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {**_publication_response(plan), "created": created}


@router.post("/publication-plans/{plan_id}/approve", dependencies=[Depends(require_admin)])
def approve_publication_plan(
    plan_id: str,
    payload: ApprovalInput,
    service: PublicationService = Depends(get_publication_service),
) -> dict[str, Any]:
    """人工批准仍指向当前内容版本的发布计划。"""

    try:
        return _publication_response(service.approve(plan_id, payload.actor_id))
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/publication-plans/{plan_id}/execute",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin)],
)
def execute_publication_plan(
    plan_id: str,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """把已批准计划写入 Outbox，外部调用由 Worker 执行。"""

    try:
        plan = repository.enqueue_publication(plan_id)
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _publication_response(plan)


@router.post("/publication-plans/{plan_id}/reconcile", dependencies=[Depends(require_admin)])
async def reconcile_publication_plan(
    plan_id: str,
    service: PublicationService = Depends(get_publication_service),
) -> dict[str, Any]:
    """核对 Unknown 状态的远端结果，禁止盲目重试。"""

    try:
        return _publication_response(await service.reconcile(plan_id))
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/publication-plans/{plan_id}", dependencies=[Depends(require_admin)])
def get_publication_plan(
    plan_id: str,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """查询发布或人工交接状态。"""

    try:
        return _publication_response(repository.get_publication_plan(plan_id))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/publication-plans/{plan_id}/handoff-package", dependencies=[Depends(require_admin)])
def get_handoff_package(
    plan_id: str,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """下载不支持自动能力时的完整人工发布包。"""

    try:
        plan = repository.get_publication_plan(plan_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return plan.handoff_package


@router.post("/publication-plans/{plan_id}/manual-result", dependencies=[Depends(require_admin)])
def confirm_manual_result(
    plan_id: str,
    payload: ManualPublicationResultInput,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """由用户确认人工发布结果并保存公开链接。"""

    plan = repository.get_publication_plan(plan_id)
    if plan.state != PublicationState.MANUAL_HANDOFF.value:
        raise HTTPException(status_code=422, detail="当前计划不是待人工回填状态")
    plan.handoff_package = {**plan.handoff_package, "public_url": str(payload.public_url)}
    repository.session.commit()
    return _publication_response(repository.update_publication(plan.id, PublicationState.PUBLISHED))


@router.post("/imports/metrics", dependencies=[Depends(require_admin)])
def import_metric(
    payload: MetricInput,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """导入保留原始平台语义的指标观测。"""

    metric = repository.add_metric(payload.model_dump(mode="python"))
    return {
        "id": metric.id,
        "metric_name": metric.metric_name,
        "metric_value": metric.metric_value,
        "source_type": metric.source_type,
        "source_id": metric.source_id,
        "observed_at": metric.observed_at.isoformat(),
    }


@router.post("/analytics/content/{content_id}/review", dependencies=[Depends(require_admin)])
def review_content(
    content_id: str,
    payload: ReviewInput,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """生成观察、假设、局限和下一步实验。"""

    try:
        return repository.metric_review(content_id, payload.metric_name)
    except LookupError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/strategy-memories", dependencies=[Depends(require_admin)])
def create_strategy_memory(
    payload: StrategyMemoryInput,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """创建默认未生效的策略记忆候选。"""

    memory = repository.create_strategy_memory(payload.content, payload.evidence_ids)
    return _memory_response(memory)


@router.post("/strategy-memories/{memory_id}/decision", dependencies=[Depends(require_admin)])
def decide_strategy_memory(
    memory_id: str,
    payload: StrategyMemoryDecision,
    repository: SQLAlchemyRepository = Depends(get_repository),
) -> dict[str, Any]:
    """由用户确认或撤销策略记忆。"""

    try:
        memory = repository.set_strategy_memory(memory_id, payload.confirmed)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _memory_response(memory)


def _read_evidence_rows(filename: str, content: bytes) -> list[dict[str, Any]]:
    """读取 CSV/XLSX 的首个工作表并返回字段字典。"""

    required = {"title", "content", "source_id", "observed_at"}
    if filename.lower().endswith(".csv"):
        rows = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
    elif filename.lower().endswith(".xlsx"):
        workbook = CalamineWorkbook.from_filelike(io.BytesIO(content))
        values = workbook.get_sheet_by_index(0).to_python()
        if not values:
            return []
        headers = [str(item) for item in values[0]]
        rows = [dict(zip(headers, row, strict=False)) for row in values[1:]]
    else:
        raise ValueError("仅支持 .csv 或 .xlsx 文件")
    if not rows:
        raise ValueError("导入文件没有数据")
    missing = required - set(rows[0])
    if missing:
        raise ValueError(f"导入文件缺少字段：{', '.join(sorted(missing))}")
    return rows


def _profile_response(profile) -> dict[str, Any]:
    """序列化不包含内部存储字段的画像响应。"""

    return {
        "id": profile.id,
        "goals": profile.goals,
        "skills": profile.skills,
        "resources": profile.resources,
        "audience": profile.audience,
        "weekly_hours": profile.weekly_hours,
        "version": profile.version,
    }


def _evidence_response(item) -> dict[str, Any]:
    """序列化证据及其完整数据来源。"""

    return {
        "id": item.id,
        "title": item.title,
        "content": item.content,
        "source_type": item.source_type,
        "source_id": item.source_id,
        "observed_at": item.observed_at.isoformat(),
        "confidence": item.confidence,
        "raw_batch_id": item.raw_batch_id,
    }


def _content_response(repository: SQLAlchemyRepository, content_id: str) -> dict[str, Any]:
    """聚合内容母版、风险结果和当前平台变体。"""

    content = repository.get_content(content_id)
    version = repository.get_current_version(content_id)
    variants = repository.list_variants(content_id)
    return {
        "id": content.id,
        "topic": content.topic,
        "current_version": content.current_version,
        "canonical_text": version.canonical_text,
        "fact_list": version.fact_list,
        "locked_sections": version.locked_sections,
        "risk_status": content.risk_status,
        "risk_items": content.risk_items,
        "approved_version": content.approved_version,
        "variants": [
            {
                "platform": item.platform,
                "title": item.title,
                "body": item.body,
                "tags": item.tags,
            }
            for item in variants
        ],
    }


def _publication_response(plan) -> dict[str, Any]:
    """序列化发布计划但不暴露凭证或内部请求。"""

    return {
        "id": plan.id,
        "content_item_id": plan.content_item_id,
        "content_version": plan.content_version,
        "platform": plan.platform,
        "mode": plan.mode,
        "state": plan.state,
        "approved_by": plan.approved_by,
        "remote_id": plan.remote_id,
        "error_message": plan.error_message,
    }


def _capability_response(item) -> dict[str, Any]:
    """序列化连接级能力快照。"""

    return {
        "capability": item.capability,
        "support": item.support,
        "source": item.source,
        "verified_at": item.verified_at.isoformat(),
        "expires_at": item.expires_at.isoformat() if item.expires_at else None,
        "required_scopes": item.required_scopes,
        "constraints": item.constraints_json,
        "reason_code": item.reason_code,
    }


def _account_intelligence_response(snapshot) -> dict[str, Any]:
    """序列化账号情报快照，不返回外部 API Token 或 Cookie 引用。"""

    return {
        "id": snapshot.id,
        "platform": snapshot.platform,
        "query": snapshot.query,
        "status": snapshot.status,
        "account": {
            "id": snapshot.account_id,
            "name": snapshot.account_name,
            "profile_url": snapshot.profile_url,
            "avatar_url": snapshot.avatar_url,
            "description": snapshot.description,
            "follower_count": snapshot.follower_count,
            "work_count": snapshot.work_count,
        },
        "pinned_content": snapshot.pinned_content_json,
        "top_liked_content": snapshot.top_liked_content_json,
        "shop": snapshot.shop_json,
        "products": snapshot.products_json,
        "field_sources": snapshot.field_sources_json,
        "sources": snapshot.source_records_json,
        "missing_fields": snapshot.missing_fields,
        "warnings": snapshot.warnings,
        "observed_at": _iso_datetime(snapshot.observed_at),
        "created_at": _iso_datetime(snapshot.created_at),
    }


def _iso_datetime(value: datetime) -> str:
    """把 SQLite 丢失时区的时间按系统统一 UTC 语义序列化。"""

    normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return normalized.isoformat()


def _platform_response(repository: SQLAlchemyRepository) -> list[dict[str, Any]]:
    """合并平台设计基线和当前连接的动态快照。"""

    response = []
    for platform, baseline in PLATFORM_CATALOG.items():
        current = repository.list_capabilities(platform)
        response.append(
            {
                "platform": platform,
                "capabilities": (
                    [_capability_response(item) for item in current] if current else baseline
                ),
                "source": "connection_snapshot" if current else "design_baseline",
            }
        )
    return response


def _memory_response(memory) -> dict[str, Any]:
    """序列化策略记忆的确认与撤销状态。"""

    if isinstance(memory, StrategyMemoryCandidateModel):
        return {
            "id": memory.id,
            "content": memory.content,
            "evidence_ids": memory.evidence_ids,
            "status": memory.status,
            "confirmed": False,
            "revoked": memory.status == "rejected",
            "source_thread_id": memory.source_thread_id,
            "source_run_id": memory.source_run_id,
            "expires_at": memory.expires_at.isoformat() if memory.expires_at else None,
        }
    return {
        "id": memory.id,
        "content": memory.content,
        "evidence_ids": memory.evidence_ids,
        "status": memory.status,
        "confirmed": memory.confirmed,
        "revoked": memory.revoked,
        "source_candidate_ids": memory.source_candidate_ids,
        "confirmed_by": memory.confirmed_by,
        "confirmed_at": memory.confirmed_at.isoformat() if memory.confirmed_at else None,
        "expires_at": memory.expires_at.isoformat() if memory.expires_at else None,
    }


def _agent_state_response(state: AgentState, *, include_data: bool) -> dict[str, Any]:
    """序列化 AgentState，并按用途选择是否返回脱敏状态数据。"""

    response: dict[str, Any] = {
        "run_id": state.run_id,
        "thread_id": state.thread_id,
        "workflow_name": state.workflow_name,
        "workflow_version": state.workflow_version,
        "status": state.status.value,
        "next_step": state.next_step,
        "step_index": state.step_index,
        "checkpoint_version": state.checkpoint_version,
        "budget": _redact_trace_value(asdict(state.budget)),
        "usage": _redact_trace_value(asdict(state.usage)),
        "cancel_requested_at": (
            state.cancel_requested_at.isoformat() if state.cancel_requested_at else None
        ),
        "last_error": state.last_error,
        "created_at": state.created_at.isoformat(),
        "updated_at": state.updated_at.isoformat(),
    }
    if include_data:
        response.update(
            {
                "input_data": _redact_trace_value(state.input_data),
                "state_data": _redact_trace_value(state.state_data),
                "output_data": _redact_trace_value(state.output_data),
            }
        )
    return response


def _agent_event_response(event: AgentEvent) -> dict[str, Any]:
    """序列化单条脱敏 Agent 事件。"""

    return {
        "id": event.id,
        "sequence": event.sequence,
        "event_type": event.event_type.value,
        "occurred_at": event.occurred_at.isoformat(),
        "step_id": event.step_id,
        "tool_call_id": event.tool_call_id,
        "artifact_id": event.artifact_id,
        "payload": _redact_trace_value(event.payload),
    }


def _tool_call_response(item: ToolCall) -> dict[str, Any]:
    """序列化 Tool 调用但不暴露敏感参数。"""

    return {
        "id": item.id,
        "step_id": item.step_id,
        "tool_name": item.tool_name,
        "status": item.status.value,
        "attempt": item.attempt,
        "timeout_seconds": item.timeout_seconds,
        "arguments": _redact_trace_value(item.arguments),
        "result": _redact_trace_value(item.result),
        "error_code": item.error_code,
        "error_message": item.error_message,
        "requested_at": item.requested_at.isoformat(),
        "started_at": item.started_at.isoformat() if item.started_at else None,
        "completed_at": item.completed_at.isoformat() if item.completed_at else None,
    }


def _artifact_response(item: Artifact) -> dict[str, Any]:
    """序列化 Artifact 引用和完整性信息。"""

    return {
        "id": item.id,
        "step_id": item.step_id,
        "kind": item.kind.value,
        "name": item.name,
        "locator": item.locator,
        "media_type": item.media_type,
        "size_bytes": item.size_bytes,
        "sha256": item.sha256,
        "metadata": _redact_trace_value(item.metadata),
        "created_at": item.created_at.isoformat(),
    }


def _redact_trace_value(value: Any) -> Any:
    """递归移除 Trace 中可能包含凭证的键值。"""

    if isinstance(value, dict):
        return {
            str(key): (
                "[REDACTED]" if _is_sensitive_trace_key(str(key)) else _redact_trace_value(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_trace_value(item) for item in value]
    return value


def _is_sensitive_trace_key(key: str) -> bool:
    """识别凭证字段，同时保留 input_tokens 等非敏感计数。"""

    normalized = key.lower().replace("-", "_")
    if any(
        fragment in normalized
        for fragment in ("cookie", "authorization", "secret", "password", "api_key")
    ):
        return True
    return normalized == "token" or normalized.endswith("_token") or normalized.endswith("token")
