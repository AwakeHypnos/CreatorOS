"""账号情报查询 API 集成测试。"""

from creatoros.bootstrap.api import app
from creatoros.domain.models import (
    AccountContent,
    AccountLookupMethod,
    AccountProduct,
    AccountSourceResult,
    DataSourceType,
    utc_now,
)
from creatoros.presentation.api import get_account_intelligence_sources


class StubLicensedSource:
    """提供不访问网络的许可数据来源。"""

    method = AccountLookupMethod.LICENSED_API

    def supports(self, platform: str, query: str) -> bool:
        """测试来源支持全部合法平台名称查询。"""

        return bool(platform and query)

    async def fetch(self, platform: str, query: str) -> AccountSourceResult:
        """返回覆盖用户需求全部字段的许可数据。"""

        return AccountSourceResult(
            source_type=DataSourceType.LICENSED,
            source_id=f"licensed://{platform}/account-1",
            observed_at=utc_now(),
            account_id="account-1",
            account_name=query,
            profile_url="https://provider.example.com/account-1",
            description="账号简介",
            follower_count=1234,
            work_count=56,
            contents=(
                AccountContent(
                    title="置顶作品",
                    url="https://provider.example.com/pinned",
                    like_count=100,
                    is_pinned=True,
                ),
                AccountContent(
                    title="最高赞作品",
                    url="https://provider.example.com/top",
                    like_count=999,
                ),
            ),
            shop={"name": "账号店铺", "url": "https://provider.example.com/shop"},
            products=(
                AccountProduct(
                    name="商品一",
                    url="https://provider.example.com/product-1",
                    price="88.00",
                ),
            ),
        )


def test_lookup_persists_complete_field_provenance(client) -> None:
    """名称查询必须返回完整字段并可通过快照 ID 再读取。"""

    app.dependency_overrides[get_account_intelligence_sources] = lambda: [StubLicensedSource()]

    response = client.post(
        "/api/v1/account-intelligence/lookups",
        json={
            "platform": "douyin",
            "query": "目标账号",
            "methods": ["licensed_api"],
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "complete"
    assert payload["account"]["follower_count"] == 1234
    assert payload["pinned_content"]["title"] == "置顶作品"
    assert payload["top_liked_content"]["title"] == "最高赞作品"
    assert payload["products"][0]["name"] == "商品一"
    assert payload["field_sources"]["follower_count"]["source_type"] == "licensed"
    assert payload["missing_fields"] == []

    cached = client.get(f"/api/v1/account-intelligence/lookups/{payload['id']}")
    assert cached.status_code == 200
    assert cached.json() == payload


def test_name_lookup_without_data_api_returns_action_required(client) -> None:
    """未配置名称解析 API 时必须说明动作，不能伪造空账号。"""

    app.dependency_overrides[get_account_intelligence_sources] = lambda: []

    response = client.post(
        "/api/v1/account-intelligence/lookups",
        json={"platform": "xiaohongshu", "query": "未配置账号"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "action_required"
    assert response.json()["account"]["name"] is None
    assert "名称查询需要配置" in response.json()["warnings"][0]
