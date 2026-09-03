"""账号情报查询的应用编排。"""

from dataclasses import asdict
from datetime import datetime
from typing import Any

from creatoros.application.ports import AccountIntelligenceSource
from creatoros.domain.models import (
    AccountContent,
    AccountLookupMethod,
    AccountLookupStatus,
    AccountProduct,
    AccountSourceResult,
    utc_now,
)
from creatoros.infrastructure.database import AccountIntelligenceSnapshotModel
from creatoros.infrastructure.repository import SQLAlchemyRepository

REQUESTED_FIELDS = (
    "description",
    "follower_count",
    "work_count",
    "pinned_content",
    "top_liked_content",
    "shop",
    "products",
)


class AccountIntelligenceService:
    """按用户允许的来源顺序聚合账号、作品和店铺字段。"""

    def __init__(
        self,
        repository: SQLAlchemyRepository,
        sources: list[AccountIntelligenceSource],
    ) -> None:
        """注入租户仓储和不会直接暴露凭证的来源适配器。"""

        self.repository = repository
        self.sources = sources

    async def lookup(
        self,
        platform: str,
        query: str,
        methods: list[AccountLookupMethod],
    ) -> AccountIntelligenceSnapshotModel:
        """执行查询、合并字段来源并持久化不可混淆的结果快照。"""

        selected = [
            source
            for method in methods
            for source in self.sources
            if source.method == method and source.supports(platform, query)
        ]
        results: list[AccountSourceResult] = []
        warnings: list[str] = []
        attempted = False
        for source in selected:
            attempted = True
            try:
                results.append(await source.fetch(platform, query))
            except Exception as exc:
                warnings.append(f"{source.method.value}：{self._safe_error(exc)}")

        if not selected:
            warnings.append(self._action_hint(query, methods))
        payload = self._merge(platform, query, results, warnings, attempted)
        return self.repository.save_account_intelligence_snapshot(payload)

    @staticmethod
    def _merge(
        platform: str,
        query: str,
        results: list[AccountSourceResult],
        warnings: list[str],
        attempted: bool,
    ) -> dict[str, Any]:
        """优先保留先到的字段，并为每个最终值记录实际来源。"""

        payload: dict[str, Any] = {
            "platform": platform,
            "query": query,
            "account_id": None,
            "account_name": None,
            "profile_url": None,
            "avatar_url": None,
            "description": None,
            "follower_count": None,
            "work_count": None,
            "pinned_content_json": None,
            "top_liked_content_json": None,
            "shop_json": None,
            "products_json": [],
            "field_sources_json": {},
            "source_records_json": [],
        }
        top_like_count: int | None = None
        for result in results:
            evidence = _source_evidence(result)
            payload["source_records_json"].append({**evidence, "warnings": list(result.warnings)})
            warnings.extend(result.warnings)
            for field in (
                "account_id",
                "account_name",
                "profile_url",
                "avatar_url",
                "description",
                "follower_count",
                "work_count",
            ):
                if payload[field] is None and getattr(result, field) is not None:
                    payload[field] = getattr(result, field)
                    payload["field_sources_json"][field] = evidence

            pinned = next((item for item in result.contents if item.is_pinned), None)
            if payload["pinned_content_json"] is None and pinned is not None:
                payload["pinned_content_json"] = _content_payload(pinned)
                payload["field_sources_json"]["pinned_content"] = evidence

            liked = max(
                (item for item in result.contents if item.like_count is not None),
                key=lambda item: item.like_count or 0,
                default=None,
            )
            if liked is not None and (
                top_like_count is None or (liked.like_count or 0) > top_like_count
            ):
                top_like_count = liked.like_count or 0
                payload["top_liked_content_json"] = _content_payload(liked)
                payload["field_sources_json"]["top_liked_content"] = evidence

            if payload["shop_json"] is None and result.shop is not None:
                payload["shop_json"] = result.shop
                payload["field_sources_json"]["shop"] = evidence
            if not payload["products_json"] and result.products:
                payload["products_json"] = [_product_payload(item) for item in result.products]
                payload["field_sources_json"]["products"] = evidence

        missing = [field for field in REQUESTED_FIELDS if not _has_field(payload, field)]
        if results and not missing:
            status = AccountLookupStatus.COMPLETE
        elif results:
            status = AccountLookupStatus.PARTIAL
        elif attempted:
            status = AccountLookupStatus.FAILED
        else:
            status = AccountLookupStatus.ACTION_REQUIRED
        payload["status"] = status.value
        payload["missing_fields"] = missing
        payload["warnings"] = list(dict.fromkeys(warnings))
        payload["observed_at"] = max(
            (result.observed_at for result in results),
            default=utc_now(),
        )
        return payload

    @staticmethod
    def _action_hint(query: str, methods: list[AccountLookupMethod]) -> str:
        """在没有可执行来源时返回具体配置动作。"""

        is_url = query.startswith(("https://", "http://"))
        if not is_url:
            return "名称查询需要配置许可/官方数据 API 或 Brave Search API；也可改用账号主页链接"
        if AccountLookupMethod.PUBLIC_WEB not in methods:
            return "主页链接查询需要启用 public_web，或配置远程数据 API"
        return "主页域名与所选平台不匹配，或当前来源未配置"

    @staticmethod
    def _safe_error(exc: Exception) -> str:
        """限制外部异常长度，避免响应携带凭证或完整页面。"""

        message = str(exc).replace("\n", " ").strip() or "外部来源调用失败"
        return message[:240]


def _source_evidence(result: AccountSourceResult) -> dict[str, str]:
    """把单一来源转换成可存储的字段证据。"""

    return {
        "source_type": result.source_type.value,
        "source_id": result.source_id,
        "observed_at": result.observed_at.isoformat(),
    }


def _content_payload(content: AccountContent) -> dict[str, Any]:
    """序列化作品并保留空指标与真实零值的区别。"""

    payload = asdict(content)
    published_at = payload.get("published_at")
    if isinstance(published_at, datetime):
        payload["published_at"] = published_at.isoformat()
    return payload


def _product_payload(product: AccountProduct) -> dict[str, Any]:
    """序列化公开商品摘要。"""

    return asdict(product)


def _has_field(payload: dict[str, Any], field: str) -> bool:
    """按外部字段名检查标准化快照是否具有有效值。"""

    if field in {"pinned_content", "top_liked_content", "shop"}:
        return payload[f"{field}_json"] is not None
    if field == "products":
        return bool(payload["products_json"])
    return payload[field] is not None
