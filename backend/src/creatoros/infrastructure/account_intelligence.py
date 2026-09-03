"""账号情报的远程 API 与网页采集适配器。"""

import json
import os
import re
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from creatoros.config import Settings
from creatoros.domain.models import (
    AccountContent,
    AccountLookupMethod,
    AccountProduct,
    AccountSourceResult,
    DataSourceType,
    utc_now,
)

PLATFORM_HOSTS = {
    "douyin": ("douyin.com", "iesdouyin.com"),
    "xiaohongshu": ("xiaohongshu.com", "xhslink.com"),
    "wechat_official": ("mp.weixin.qq.com", "weixin.qq.com"),
}
BRAVE_SEARCH_API_URL = "https://api.search.brave.com/res/v1/web/search"
PLATFORM_SEARCH_TERMS = {
    "douyin": ("抖音", "site:douyin.com/user/"),
    "xiaohongshu": ("小红书", "site:xiaohongshu.com/user/profile/"),
    "wechat_official": ("微信公众号", "site:mp.weixin.qq.com"),
}
ACCOUNT_KEYS = {
    "account_id": ("account_id", "user_id", "uid", "sec_uid", "author_id", "id"),
    "account_name": ("account_name", "nickname", "nick_name", "user_name", "name"),
    "avatar_url": ("avatar_url", "avatar", "avatar_larger", "head_image_url"),
    "description": ("description", "desc", "signature", "introduction", "bio"),
    "follower_count": ("follower_count", "followers", "fans", "fans_count", "total_fans"),
    "work_count": ("work_count", "works_count", "aweme_count", "note_count", "notes"),
}
CONTENT_TITLE_KEYS = ("title", "desc", "description", "content", "name")
CONTENT_URL_KEYS = ("url", "share_url", "web_url", "note_url", "article_url")
CONTENT_LIKE_KEYS = ("like_count", "digg_count", "liked_count", "likes")
CONTENT_PIN_KEYS = ("is_pinned", "is_top", "top", "pinned")


class AccountSourceError(RuntimeError):
    """封装经过脱敏的外部账号来源错误。"""


class RemoteAccountDataAPISource:
    """调用已配置的许可或官方账号数据 API。"""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        """绑定服务端 API 配置；Token 不进入查询参数和持久化结果。"""

        self.settings = settings
        self.client = client
        self.source_type = (
            DataSourceType.OFFICIAL_API
            if settings.account_data_api_source_type == "official_api"
            else DataSourceType.LICENSED
        )
        self.method = (
            AccountLookupMethod.OFFICIAL_API
            if self.source_type == DataSourceType.OFFICIAL_API
            else AccountLookupMethod.LICENSED_API
        )

    def supports(self, platform: str, query: str) -> bool:
        """远程数据 API 可以解析受支持平台的名称或主页链接。"""

        return bool(
            self.settings.account_data_api_base_url and platform in PLATFORM_HOSTS and query
        )

    async def fetch(self, platform: str, query: str) -> AccountSourceResult:
        """按稳定 JSON 契约查询并标准化账号、作品与商品。"""

        base_url = self.settings.account_data_api_base_url.rstrip("/")
        headers = {"Accept": "application/json"}
        if self.settings.account_data_api_token:
            headers["Authorization"] = f"Bearer {self.settings.account_data_api_token}"
        response = await self._request(
            "GET",
            f"{base_url}/accounts/lookup",
            params={"platform": platform, "query": query},
            headers=headers,
        )
        if not response.is_success:
            raise AccountSourceError(f"数据 API 返回 HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise AccountSourceError("数据 API 返回了无法解析的 JSON") from exc
        if not isinstance(data, dict):
            raise AccountSourceError("数据 API 返回结构不是对象")
        return _result_from_mapping(
            data,
            source_type=self.source_type,
            source_id=_remote_source_id(base_url, platform, data),
            fallback_profile_url=query if _is_http_url(query) else None,
        )

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """复用测试 Client，生产环境则为单次请求安全关闭连接。"""

        if self.client is not None:
            return await self.client.request(method, url, **kwargs)
        async with httpx.AsyncClient(
            timeout=self.settings.account_intelligence_timeout_seconds
        ) as client:
            return await client.request(method, url, **kwargs)


class PublicWebAccountSource:
    """只读取平台允许公开访问的主页或文章 HTML。"""

    method = AccountLookupMethod.PUBLIC_WEB

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        """注入超时配置和可替换 HTTP Client。"""

        self.settings = settings
        self.client = client

    def supports(self, platform: str, query: str) -> bool:
        """仅接受 HTTPS 且域名属于目标平台的公开链接。"""

        return _is_allowed_platform_url(platform, query)

    async def fetch(self, platform: str, query: str) -> AccountSourceResult:
        """抓取公开 HTML，并从标准元数据和页面 JSON 提取可证明字段。"""

        response = await self._get_with_safe_redirects(platform, query, {})
        return _result_from_html(
            response.text,
            source_type=DataSourceType.PUBLIC_WEB,
            source_id=str(response.url),
            profile_url=str(response.url),
        )

    async def _get_with_safe_redirects(
        self,
        platform: str,
        query: str,
        extra_headers: dict[str, str],
    ) -> httpx.Response:
        """逐次校验重定向目标，避免平台链接被利用进行 SSRF。"""

        url = query
        headers = {
            "Accept": "text/html,application/xhtml+xml",
            "User-Agent": "CreatorOS-Research/0.1 (+account-intelligence)",
            **extra_headers,
        }
        for _ in range(4):
            if not _is_allowed_platform_url(platform, url):
                raise AccountSourceError("页面域名与所选平台不匹配")
            response = await self._request("GET", url, headers=headers, follow_redirects=False)
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location")
                if not location:
                    raise AccountSourceError("平台返回了缺少目标地址的重定向")
                url = urljoin(url, location)
                continue
            if not response.is_success:
                raise AccountSourceError(f"公开页面返回 HTTP {response.status_code}")
            content_type = response.headers.get("content-type", "")
            if "html" not in content_type.lower() and not response.text.lstrip().startswith("<"):
                raise AccountSourceError("公开链接没有返回 HTML 页面")
            return response
        raise AccountSourceError("平台页面重定向次数超过限制")

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """复用测试 Client，生产环境则为单次请求安全关闭连接。"""

        if self.client is not None:
            return await self.client.request(method, url, **kwargs)
        async with httpx.AsyncClient(
            timeout=self.settings.account_intelligence_timeout_seconds
        ) as client:
            return await client.request(method, url, **kwargs)


class AuthenticatedWebAccountSource(PublicWebAccountSource):
    """使用服务端密钥引用读取用户明确配置的登录态页面。"""

    method = AccountLookupMethod.AUTHENTICATED_WEB

    def supports(self, platform: str, query: str) -> bool:
        """只有配置 Cookie 引用并提供平台链接时才启用。"""

        return bool(
            self.settings.account_research_cookie_refs.get(platform)
            and _is_allowed_platform_url(platform, query)
        )

    async def fetch(self, platform: str, query: str) -> AccountSourceResult:
        """解析密钥引用发送 Cookie，但不记录 Cookie 或引用内容。"""

        reference = self.settings.account_research_cookie_refs.get(platform, "")
        cookie = _resolve_cookie_reference(reference)
        response = await self._get_with_safe_redirects(platform, query, {"Cookie": cookie})
        return _result_from_html(
            response.text,
            source_type=DataSourceType.AUTHENTICATED_WEB,
            source_id=str(response.url),
            profile_url=str(response.url),
        )


class SearchResolvedAccountSource:
    """通过许可搜索 API 把账号名称解析为平台页面后复用网页采集器。"""

    def __init__(
        self,
        settings: Settings,
        page_source: PublicWebAccountSource,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """绑定目标网页来源；搜索凭证只用于服务端名称解析请求。"""

        self.settings = settings
        self.page_source = page_source
        self.client = client
        self.method = page_source.method

    def supports(self, platform: str, query: str) -> bool:
        """仅在配置搜索 API、输入名称且下游页面来源可用时启用。"""

        if not self.settings.brave_search_api_key or platform not in PLATFORM_HOSTS:
            return False
        if _is_http_url(query) or not query.strip():
            return False
        if self.method == AccountLookupMethod.AUTHENTICATED_WEB:
            return bool(self.settings.account_research_cookie_refs.get(platform))
        return self.method == AccountLookupMethod.PUBLIC_WEB

    async def fetch(self, platform: str, query: str) -> AccountSourceResult:
        """解析经过名称校验的平台页面，并保留页面本身作为字段证据。"""

        profile_url = await self._resolve_profile_url(platform, query)
        result = await self.page_source.fetch(platform, profile_url)
        discovery_warning = f"账号名称经 Brave Search API 解析为平台页面：{profile_url}"
        return replace(result, warnings=(discovery_warning, *result.warnings))

    async def _resolve_profile_url(self, platform: str, query: str) -> str:
        """查询 Brave 官方端点并选取名称、域名和路径均匹配的候选。"""

        platform_label, site_term = PLATFORM_SEARCH_TERMS[platform]
        response = await self._request(
            "GET",
            BRAVE_SEARCH_API_URL,
            headers={
                "Accept": "application/json",
                "X-Subscription-Token": self.settings.brave_search_api_key,
            },
            params={
                "q": f'"{query.strip()}" {platform_label} {site_term}',
                "count": 10,
                "country": "CN",
                "search_lang": "zh-hans",
                "ui_lang": "zh-CN",
                "safesearch": "strict",
            },
        )
        if not response.is_success:
            raise AccountSourceError(f"名称解析 API 返回 HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise AccountSourceError("名称解析 API 返回了无法解析的 JSON") from exc
        candidate = _select_search_candidate(platform, query, data)
        if candidate is None:
            raise AccountSourceError("没有找到名称与平台均匹配的公开页面，请改用主页链接")
        return candidate

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """复用测试 Client，生产环境则限制超时并关闭连接。"""

        if self.client is not None:
            return await self.client.request(method, url, **kwargs)
        async with httpx.AsyncClient(
            timeout=self.settings.account_intelligence_timeout_seconds
        ) as client:
            return await client.request(method, url, **kwargs)


class _PageMetadataParser(HTMLParser):
    """提取标准 Meta 标签与 JSON Script，不执行页面脚本。"""

    def __init__(self) -> None:
        """初始化页面元数据和脚本收集容器。"""

        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title_parts: list[str] = []
        self.scripts: list[str] = []
        self._in_title = False
        self._script_type: str | None = None
        self._script_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """记录 Meta、Title 和可解析 JSON Script 的开始位置。"""

        values = {key.lower(): value for key, value in attrs if value is not None}
        if tag.lower() == "meta" and values.get("content"):
            key = values.get("property") or values.get("name")
            if key:
                self.meta[key.lower()] = values["content"]
        elif tag.lower() == "title":
            self._in_title = True
        elif tag.lower() == "script":
            script_type = values.get("type", "").lower()
            if script_type in {"application/json", "application/ld+json"}:
                self._script_type = script_type
                self._script_parts = []

    def handle_data(self, data: str) -> None:
        """收集 Title 与 JSON Script 文本。"""

        if self._in_title:
            self.title_parts.append(data)
        if self._script_type:
            self._script_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        """结束标签时固定当前脚本内容。"""

        if tag.lower() == "title":
            self._in_title = False
        elif tag.lower() == "script" and self._script_type:
            script = "".join(self._script_parts).strip()
            if script:
                self.scripts.append(script)
            self._script_type = None
            self._script_parts = []


def build_account_intelligence_sources(settings: Settings) -> list[Any]:
    """按最小权限顺序构建当前环境实际配置的账号来源。"""

    sources: list[Any] = []
    if settings.account_data_api_base_url:
        sources.append(RemoteAccountDataAPISource(settings))
    public_source = PublicWebAccountSource(settings)
    sources.append(public_source)
    if settings.brave_search_api_key:
        sources.append(SearchResolvedAccountSource(settings, public_source))
    if any(settings.account_research_cookie_refs.values()):
        authenticated_source = AuthenticatedWebAccountSource(settings)
        sources.append(authenticated_source)
        if settings.brave_search_api_key:
            sources.append(SearchResolvedAccountSource(settings, authenticated_source))
    return sources


def _result_from_html(
    html: str,
    *,
    source_type: DataSourceType,
    source_id: str,
    profile_url: str,
) -> AccountSourceResult:
    """从 HTML 标准元数据和 JSON 节点生成保守的账号结果。"""

    if len(html) > 8_000_000:
        raise AccountSourceError("平台页面超过 8MB 解析上限")
    parser = _PageMetadataParser()
    parser.feed(html)
    payloads: list[Any] = []
    for script in parser.scripts:
        try:
            payloads.append(json.loads(script))
        except (json.JSONDecodeError, ValueError):
            continue
    account = _best_account_mapping(payloads)
    meta_name = parser.meta.get("og:title") or "".join(parser.title_parts).strip()
    meta_description = parser.meta.get("og:description") or parser.meta.get("description")
    contents = _extract_contents(payloads)
    shop, products = _extract_commerce(payloads)
    result = AccountSourceResult(
        source_type=source_type,
        source_id=source_id,
        observed_at=utc_now(),
        account_id=_as_text(_lookup(account, ACCOUNT_KEYS["account_id"])),
        account_name=_as_text(_lookup(account, ACCOUNT_KEYS["account_name"])) or meta_name or None,
        profile_url=parser.meta.get("og:url") or profile_url,
        avatar_url=(
            _as_text(_lookup(account, ACCOUNT_KEYS["avatar_url"])) or parser.meta.get("og:image")
        ),
        description=(_as_text(_lookup(account, ACCOUNT_KEYS["description"])) or meta_description),
        follower_count=_as_int(_lookup(account, ACCOUNT_KEYS["follower_count"])),
        work_count=_as_int(_lookup(account, ACCOUNT_KEYS["work_count"])),
        contents=tuple(contents),
        shop=shop,
        products=tuple(products),
        warnings=("网页字段来自当前 HTML 快照，页面改版或反爬可能导致缺失",),
    )
    if not _has_extractable_account_data(result):
        raise AccountSourceError("平台页面返回应用壳或未暴露可解析的账号字段")
    return result


def _result_from_mapping(
    data: dict[str, Any],
    *,
    source_type: DataSourceType,
    source_id: str,
    fallback_profile_url: str | None,
) -> AccountSourceResult:
    """把远程 API 的稳定 JSON 契约转换为领域结果。"""

    account_value = data.get("account")
    account = account_value if isinstance(account_value, dict) else data
    contents: list[AccountContent] = []
    contents_value = data.get("contents") or data.get("works") or []
    if isinstance(contents_value, list):
        for value in contents_value:
            if isinstance(value, dict):
                content = _content_from_mapping(value)
                if content is not None:
                    contents.append(content)
    products: list[AccountProduct] = []
    products_value = data.get("products") or []
    if isinstance(products_value, list):
        for value in products_value:
            if isinstance(value, dict):
                product = _product_from_mapping(value)
                if product is not None:
                    products.append(product)
    shop_value = data.get("shop")
    shop = shop_value if isinstance(shop_value, dict) else None
    return AccountSourceResult(
        source_type=source_type,
        source_id=source_id,
        observed_at=_as_datetime(data.get("observed_at")) or utc_now(),
        account_id=_as_text(_lookup(account, ACCOUNT_KEYS["account_id"])),
        account_name=_as_text(_lookup(account, ACCOUNT_KEYS["account_name"])),
        profile_url=_as_text(account.get("profile_url")) or fallback_profile_url,
        avatar_url=_as_text(_lookup(account, ACCOUNT_KEYS["avatar_url"])),
        description=_as_text(_lookup(account, ACCOUNT_KEYS["description"])),
        follower_count=_as_int(_lookup(account, ACCOUNT_KEYS["follower_count"])),
        work_count=_as_int(_lookup(account, ACCOUNT_KEYS["work_count"])),
        contents=tuple(contents),
        shop=shop,
        products=tuple(products),
        warnings=tuple(str(item)[:240] for item in data.get("warnings", []) if item),
    )


def _best_account_mapping(payloads: list[Any]) -> dict[str, Any]:
    """选择命中账号字段最多的 JSON 对象，避免误把作品作者片段当主页。"""

    candidates = [item for payload in payloads for item in _iter_mappings(payload)]
    if not candidates:
        return {}

    def score(item: dict[str, Any]) -> int:
        """按账号字段覆盖数计算候选可信度。"""

        return sum(_lookup(item, aliases) is not None for aliases in ACCOUNT_KEYS.values())

    return max(candidates, key=score)


def _extract_contents(payloads: list[Any]) -> list[AccountContent]:
    """从页面 JSON 中提取最多两百条具备标题和链接的作品。"""

    by_url: dict[str, AccountContent] = {}
    for payload in payloads:
        for value in _iter_mappings(payload):
            content = _content_from_mapping(value)
            if content is not None and content.url not in by_url:
                by_url[content.url] = content
                if len(by_url) >= 200:
                    return list(by_url.values())
    return list(by_url.values())


def _extract_commerce(payloads: list[Any]) -> tuple[dict[str, Any] | None, list[AccountProduct]]:
    """从显式 shop/products 节点提取店铺与商品，避免猜测普通作品。"""

    shop: dict[str, Any] | None = None
    products: dict[str, AccountProduct] = {}
    for payload in payloads:
        for value in _iter_mappings(payload):
            if shop is None and isinstance(value.get("shop"), dict):
                shop = _clean_public_mapping(value["shop"])
            product_values = value.get("products") or value.get("product_list")
            if not isinstance(product_values, list):
                continue
            for raw in product_values:
                if not isinstance(raw, dict):
                    continue
                product = _product_from_mapping(raw)
                if product is not None:
                    products[product.url or product.name] = product
    return shop, list(products.values())[:100]


def _content_from_mapping(value: dict[str, Any]) -> AccountContent | None:
    """只接受同时具有标题和 HTTP 链接的作品对象。"""

    title = _as_text(_lookup(value, CONTENT_TITLE_KEYS))
    url = _as_text(_lookup(value, CONTENT_URL_KEYS))
    if not title or not url or not _is_http_url(url):
        return None
    return AccountContent(
        title=title[:500],
        url=url,
        like_count=_as_int(_lookup(value, CONTENT_LIKE_KEYS)),
        is_pinned=_as_bool(_lookup(value, CONTENT_PIN_KEYS)),
        published_at=_as_datetime(value.get("published_at") or value.get("create_time")),
    )


def _product_from_mapping(value: dict[str, Any]) -> AccountProduct | None:
    """把远程商品对象转换为不含私有交易字段的公开摘要。"""

    name = _as_text(value.get("name") or value.get("title") or value.get("product_name"))
    if not name:
        return None
    url = _as_text(value.get("url") or value.get("product_url"))
    return AccountProduct(
        name=name[:500],
        url=url if url and _is_http_url(url) else None,
        price=_as_text(value.get("price")),
        image_url=_as_text(value.get("image_url") or value.get("image")),
    )


def _iter_mappings(value: Any) -> Iterable[dict[str, Any]]:
    """深度遍历 JSON 映射，供字段探测复用。"""

    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _iter_mappings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_mappings(child)


def _lookup(value: dict[str, Any], aliases: tuple[str, ...]) -> Any:
    """按别名顺序读取第一个非空字段。"""

    for key in aliases:
        item = value.get(key)
        if item is not None and item != "":
            return item
    return None


def _as_text(value: Any) -> str | None:
    """把简单标量安全转换为文本。"""

    if isinstance(value, (str, int, float)):
        text = str(value).strip()
        return text or None
    return None


def _as_int(value: Any) -> int | None:
    """解析整数以及网页常见的万、亿缩写。"""

    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return max(0, int(value))
    if not isinstance(value, str):
        return None
    text = value.strip().replace(",", "")
    matched = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([万亿]?)", text)
    if not matched:
        return None
    multiplier = {"": 1, "万": 10_000, "亿": 100_000_000}[matched.group(2)]
    return max(0, int(float(matched.group(1)) * multiplier))


def _as_bool(value: Any) -> bool:
    """解析平台 JSON 常见的置顶布尔表示。"""

    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes", "top", "pinned"}


def _as_datetime(value: Any) -> datetime | None:
    """解析 ISO 时间或秒级 Unix 时间戳。"""

    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _clean_public_mapping(value: dict[str, Any]) -> dict[str, Any]:
    """只保留店铺展示需要的简单字段，避免持久化未知私有结构。"""

    allowed = ("id", "name", "url", "description", "logo_url")
    return {key: value[key] for key in allowed if isinstance(value.get(key), (str, int, float))}


def _is_http_url(value: str) -> bool:
    """判断文本是否为普通 HTTP(S) URL。"""

    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname)


def _has_extractable_account_data(result: AccountSourceResult) -> bool:
    """确认网页至少提供一项账号、作品或商业字段，避免把空应用壳当作成功。"""

    return any(
        (
            result.account_id,
            result.account_name,
            result.avatar_url,
            result.description,
            result.follower_count is not None,
            result.work_count is not None,
            result.contents,
            result.shop,
            result.products,
        )
    )


def _is_allowed_platform_url(platform: str, value: str) -> bool:
    """校验 HTTPS、标准端口和平台域名，阻断本地网络目标。"""

    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return False
    if parsed.port not in {None, 443}:
        return False
    host = parsed.hostname.lower()
    return any(
        host == allowed or host.endswith(f".{allowed}")
        for allowed in PLATFORM_HOSTS.get(platform, ())
    )


def _select_search_candidate(platform: str, query: str, data: Any) -> str | None:
    """从搜索结果中选择名称命中且路径代表账号公开面的最高排名页面。"""

    if not isinstance(data, dict):
        return None
    web = data.get("web")
    results = web.get("results") if isinstance(web, dict) else None
    if not isinstance(results, list):
        return None
    normalized_query = _normalize_search_text(query)
    for item in results:
        if not isinstance(item, dict):
            continue
        url = _as_text(item.get("url"))
        if not url or not _is_platform_profile_candidate(platform, url):
            continue
        searchable = " ".join(
            str(item.get(key, "")) for key in ("title", "description", "profile")
        )
        if normalized_query and normalized_query in _normalize_search_text(searchable):
            return url
    return None


def _is_platform_profile_candidate(platform: str, value: str) -> bool:
    """限制名称解析结果到可代表账号身份的公开页面路径。"""

    if not _is_allowed_platform_url(platform, value):
        return False
    parsed = urlparse(value)
    path = parsed.path.rstrip("/") or "/"
    if platform == "douyin":
        return path.startswith("/user/")
    if platform == "xiaohongshu":
        return path.startswith("/user/profile/")
    if platform == "wechat_official":
        return path == "/s" or path.startswith("/s/") or path.startswith("/mp/profile_ext")
    return False


def _normalize_search_text(value: str) -> str:
    """移除大小写、空白和标点差异，降低中文名称格式差异的影响。"""

    return re.sub(r"[\W_]+", "", value, flags=re.UNICODE).casefold()


def _resolve_cookie_reference(reference: str) -> str:
    """从环境变量或只读密钥文件解析 Cookie，拒绝 API 直接传入明文。"""

    if reference.startswith("env://"):
        name = reference.removeprefix("env://")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,127}", name):
            raise AccountSourceError("Cookie 环境变量引用格式无效")
        value = os.environ.get(name, "")
    elif reference.startswith("file://"):
        path = Path(reference.removeprefix("file://"))
        if not path.is_absolute():
            raise AccountSourceError("Cookie 密钥文件必须使用绝对路径")
        try:
            value = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise AccountSourceError("Cookie 密钥文件无法读取") from exc
    else:
        raise AccountSourceError("Cookie 只接受 env:// 或 file:// 密钥引用")
    value = value.strip()
    if not value:
        raise AccountSourceError("Cookie 密钥引用没有可用内容")
    if len(value) > 16_384 or "\n" in value or "\r" in value:
        raise AccountSourceError("Cookie 内容格式无效")
    return value


def _remote_source_id(base_url: str, platform: str, data: dict[str, Any]) -> str:
    """生成不含 Token 和原始查询词的远程来源标识。"""

    account_value = data.get("account")
    account = account_value if isinstance(account_value, dict) else data
    account_id = _as_text(_lookup(account, ACCOUNT_KEYS["account_id"])) or "resolved-account"
    parsed = urlparse(base_url)
    return f"{parsed.scheme}://{parsed.netloc}/accounts/{platform}/{account_id}"
