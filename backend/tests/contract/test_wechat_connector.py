"""微信公众号连接器 Contract Test。"""

import httpx
import pytest

from creatoros.config import Settings
from creatoros.domain.models import CapabilityName, CapabilitySupport
from creatoros.infrastructure.wechat import WeChatConnectorError, WeChatOfficialConnector


@pytest.mark.asyncio
async def test_missing_credentials_remain_conditional() -> None:
    """缺少凭证时不能把官方文档能力标记为 verified。"""

    connector = WeChatOfficialConnector(Settings())

    snapshots = await connector.verify()

    assert snapshots[0].support == CapabilitySupport.CONDITIONAL
    assert snapshots[0].reason_code == "CREDENTIAL_NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_real_calls_mark_only_successful_capabilities_verified() -> None:
    """真实读取和测试草稿都成功时才标记对应能力 verified。"""

    def handler(request: httpx.Request) -> httpx.Response:
        """模拟官方 Token、内容读取和草稿创建响应。"""

        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "secret-token", "expires_in": 7200})
        if request.url.path.endswith("/freepublish/batchget"):
            return httpx.Response(200, json={"total_count": 0, "item_count": 0, "item": []})
        if request.url.path.endswith("/draft/add"):
            return httpx.Response(200, json={"media_id": "draft-1"})
        raise AssertionError(f"unexpected path: {request.url.path}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    settings = Settings(
        wechat_official_app_id="app-id",
        wechat_official_app_secret="app-secret",
        wechat_default_thumb_media_id="thumb-id",
    )
    connector = WeChatOfficialConnector(settings, client)

    snapshots = await connector.verify(create_draft_probe=True)

    by_name = {item.capability: item for item in snapshots}
    assert by_name[CapabilityName.OWN_CONTENT_READ].support == CapabilitySupport.VERIFIED
    assert by_name[CapabilityName.DRAFT_CREATE].support == CapabilitySupport.VERIFIED
    await client.aclose()


@pytest.mark.asyncio
async def test_error_does_not_expose_credentials() -> None:
    """官方错误响应和异常文本不得包含 AppSecret。"""

    def handler(_: httpx.Request) -> httpx.Response:
        """模拟官方凭证错误。"""

        return httpx.Response(200, json={"errcode": 40013, "errmsg": "invalid appid"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    settings = Settings(
        wechat_official_app_id="bad-app",
        wechat_official_app_secret="must-not-leak",
    )
    connector = WeChatOfficialConnector(settings, client)

    with pytest.raises(WeChatConnectorError) as captured:
        await connector.verify()

    assert "must-not-leak" not in str(captured.value)
    await client.aclose()
