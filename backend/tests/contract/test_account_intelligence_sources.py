"""账号情报外部来源 Contract Test。"""

import json

import httpx
import pytest

from creatoros.config import Settings
from creatoros.domain.models import DataSourceType
from creatoros.infrastructure.account_intelligence import (
    AccountSourceError,
    AuthenticatedWebAccountSource,
    PublicWebAccountSource,
    RemoteAccountDataAPISource,
    SearchResolvedAccountSource,
)


@pytest.mark.asyncio
async def test_public_page_extracts_profile_contents_and_products() -> None:
    """公开页面只能从 HTML 元数据与 JSON 提取能够证明的字段。"""

    page_data = {
        "profile": {
            "uid": "creator-1",
            "nickname": "示例创作者",
            "signature": "专注产品研究",
            "fans_count": "1.2万",
            "aweme_count": 18,
        },
        "contents": [
            {
                "title": "置顶介绍",
                "url": "https://www.douyin.com/video/pinned",
                "digg_count": 300,
                "is_top": True,
            },
            {
                "title": "最高赞作品",
                "url": "https://www.douyin.com/video/top-liked",
                "digg_count": 900,
            },
        ],
        "shop": {"id": "shop-1", "name": "示例店铺", "url": "https://www.douyin.com/shop/1"},
        "products": [
            {
                "name": "示例商品",
                "url": "https://www.douyin.com/product/1",
                "price": "99.00",
            }
        ],
    }
    html = (
        '<html><head><meta property="og:url" content="https://www.douyin.com/user/creator-1">'
        f'<script type="application/json">{json.dumps(page_data, ensure_ascii=False)}</script>'
        "</head></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        """模拟平台公开主页并确认没有携带 Cookie。"""

        assert "cookie" not in request.headers
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    source = PublicWebAccountSource(Settings(), client)

    result = await source.fetch("douyin", "https://www.douyin.com/user/creator-1")

    assert result.source_type == DataSourceType.PUBLIC_WEB
    assert result.account_name == "示例创作者"
    assert result.follower_count == 12_000
    assert result.work_count == 18
    assert next(item for item in result.contents if item.is_pinned).title == "置顶介绍"
    assert max(item.like_count or 0 for item in result.contents) == 900
    assert result.shop == {
        "id": "shop-1",
        "name": "示例店铺",
        "url": "https://www.douyin.com/shop/1",
    }
    assert result.products[0].name == "示例商品"
    await client.aclose()


@pytest.mark.asyncio
async def test_public_page_rejects_successful_empty_application_shell() -> None:
    """HTTP 200 但没有任何账号字段的应用壳必须报告采集失败。"""

    def handler(request: httpx.Request) -> httpx.Response:
        """模拟当前常见的只有脚本入口而无首屏账号数据的平台页面。"""

        return httpx.Response(
            200,
            text=(
                '<html><head><meta charset="UTF-8"></head>'
                '<body><div id="root"></div></body></html>'
            ),
            headers={"content-type": "text/html"},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    source = PublicWebAccountSource(Settings(), client)

    with pytest.raises(AccountSourceError, match="应用壳"):
        await source.fetch("douyin", "https://www.douyin.com/user/creator-1")

    await client.aclose()


@pytest.mark.asyncio
async def test_authenticated_page_uses_secret_reference(monkeypatch) -> None:
    """登录态采集只从服务端引用解析 Cookie，且结果不包含明文。"""

    monkeypatch.setenv("CREATOROS_TEST_COOKIE", "sessionid=server-secret")

    def handler(request: httpx.Request) -> httpx.Response:
        """模拟需要登录态的页面并校验服务端请求头。"""

        assert request.headers["cookie"] == "sessionid=server-secret"
        return httpx.Response(
            200,
            text='<meta property="og:title" content="登录账号">',
            headers={"content-type": "text/html"},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    settings = Settings(
        xiaohongshu_research_cookie_ref="env://CREATOROS_TEST_COOKIE"
    )
    source = AuthenticatedWebAccountSource(settings, client)

    result = await source.fetch("xiaohongshu", "https://www.xiaohongshu.com/user/profile/1")

    assert result.source_type == DataSourceType.AUTHENTICATED_WEB
    assert result.account_name == "登录账号"
    assert "server-secret" not in result.source_id
    await client.aclose()


def test_authenticated_source_never_reuses_cookie_across_platforms() -> None:
    """小红书 Cookie 引用不能让抖音来源进入可执行列表。"""

    settings = Settings(
        xiaohongshu_research_cookie_ref="env://CREATOROS_TEST_COOKIE"
    )
    source = AuthenticatedWebAccountSource(settings)

    assert source.supports("xiaohongshu", "https://www.xiaohongshu.com/user/profile/1")
    assert not source.supports("douyin", "https://www.douyin.com/user/1")


@pytest.mark.asyncio
async def test_remote_data_api_normalizes_complete_contract() -> None:
    """许可数据 API 必须返回统一账号、作品与商品结构。"""

    def handler(request: httpx.Request) -> httpx.Response:
        """模拟许可数据 API，并校验名称查询和服务端鉴权。"""

        assert request.url.params["query"] == "示例账号"
        assert request.headers["authorization"] == "Bearer api-secret"
        return httpx.Response(
            200,
            json={
                "account": {
                    "id": "remote-1",
                    "name": "示例账号",
                    "description": "来自许可数据",
                    "followers": 500,
                    "works_count": 20,
                },
                "contents": [
                    {
                        "title": "置顶",
                        "url": "https://example.com/pinned",
                        "likes": 10,
                        "is_pinned": True,
                    }
                ],
                "products": [{"name": "商品一"}],
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    settings = Settings(
        account_data_api_base_url="https://data.example.com/v1",
        account_data_api_token="api-secret",
    )
    source = RemoteAccountDataAPISource(settings, client)

    result = await source.fetch("douyin", "示例账号")

    assert result.source_type == DataSourceType.LICENSED
    assert result.account_id == "remote-1"
    assert result.follower_count == 500
    assert result.contents[0].is_pinned is True
    assert "api-secret" not in result.source_id
    await client.aclose()


@pytest.mark.asyncio
async def test_search_resolver_discovers_public_profile_by_name() -> None:
    """名称解析必须忽略站外页和作品页，只采集名称命中的平台主页。"""

    def handler(request: httpx.Request) -> httpx.Response:
        """模拟 Brave 搜索与平台主页，并校验搜索密钥不会发给平台。"""

        if request.url.host == "api.search.brave.com":
            assert request.headers["x-subscription-token"] == "search-secret"
            assert '"目标账号"' in request.url.params["q"]
            assert "cookie" not in request.headers
            return httpx.Response(
                200,
                json={
                    "web": {
                        "results": [
                            {
                                "title": "目标账号的站外介绍",
                                "url": "https://example.com/creator",
                            },
                            {
                                "title": "目标账号的作品",
                                "url": "https://www.douyin.com/video/123",
                            },
                            {
                                "title": "目标账号 - 抖音",
                                "description": "目标账号的公开主页",
                                "url": "https://www.douyin.com/user/resolved-1",
                            },
                        ]
                    }
                },
            )
        assert request.url == httpx.URL("https://www.douyin.com/user/resolved-1")
        assert "x-subscription-token" not in request.headers
        return httpx.Response(
            200,
            text='<meta property="og:title" content="目标账号">',
            headers={"content-type": "text/html"},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    settings = Settings(brave_search_api_key="search-secret")
    page_source = PublicWebAccountSource(settings, client)
    source = SearchResolvedAccountSource(settings, page_source, client)

    result = await source.fetch("douyin", "目标账号")

    assert result.account_name == "目标账号"
    assert result.profile_url == "https://www.douyin.com/user/resolved-1"
    assert "Brave Search API" in result.warnings[0]
    assert "search-secret" not in " ".join(result.warnings)
    await client.aclose()


@pytest.mark.asyncio
async def test_search_resolver_rejects_wrong_name_and_never_sends_cookie_to_search(
    monkeypatch,
) -> None:
    """搜索摘要未命中原始名称时不得猜测账号，Cookie 也不得发往搜索服务。"""

    monkeypatch.setenv("CREATOROS_SEARCH_TEST_COOKIE", "sessionid=platform-secret")

    def handler(request: httpx.Request) -> httpx.Response:
        """返回同平台但名称不匹配的账号，验证严格拒绝。"""

        assert request.url.host == "api.search.brave.com"
        assert "cookie" not in request.headers
        return httpx.Response(
            200,
            json={
                "web": {
                    "results": [
                        {
                            "title": "另一个账号 - 小红书",
                            "url": "https://www.xiaohongshu.com/user/profile/wrong",
                        }
                    ]
                }
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    settings = Settings(
        brave_search_api_key="search-secret",
        xiaohongshu_research_cookie_ref="env://CREATOROS_SEARCH_TEST_COOKIE",
    )
    page_source = AuthenticatedWebAccountSource(settings, client)
    source = SearchResolvedAccountSource(settings, page_source, client)

    with pytest.raises(AccountSourceError, match="没有找到名称与平台均匹配"):
        await source.fetch("xiaohongshu", "目标账号")

    await client.aclose()
