"""微信公众号官方 API 连接器。"""

from datetime import timedelta
from typing import Any

import httpx

from creatoros.config import Settings
from creatoros.domain.models import (
    CapabilityName,
    CapabilitySnapshot,
    CapabilitySource,
    CapabilitySupport,
    utc_now,
)


class WeChatConnectorError(RuntimeError):
    """封装已脱敏的公众号连接器错误。"""


class WeChatOfficialConnector:
    """只使用微信公众号官方 API 的确定性连接器。"""

    platform = "wechat_official"
    api_base = "https://api.weixin.qq.com"

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        """注入密钥配置和可替换 HTTP Client，便于 Contract Test。"""

        self.settings = settings
        self.client = client or httpx.AsyncClient(timeout=15.0)

    async def verify(self, *, create_draft_probe: bool = False) -> list[CapabilitySnapshot]:
        """真实读取官方接口，并仅将成功调用的能力标记为 verified。"""

        now = utc_now()
        expires_at = now + timedelta(days=30)
        if not self._has_credentials:
            return self._conditional_snapshots(now, "CREDENTIAL_NOT_CONFIGURED")

        token = await self._get_access_token()
        read_support = CapabilitySupport.CONDITIONAL
        read_reason: str | None = "SCOPE_NOT_VERIFIED"
        read_response = await self.client.post(
            f"{self.api_base}/cgi-bin/freepublish/batchget",
            params={"access_token": token},
            json={"offset": 0, "count": 1, "no_content": 1},
        )
        read_payload = self._safe_json(read_response)
        if read_response.is_success and "errcode" not in read_payload:
            read_support = CapabilitySupport.VERIFIED
            read_reason = None
        elif read_payload.get("errcode") in {48001, 48004, 48006}:
            read_support = CapabilitySupport.UNAVAILABLE
            read_reason = "MISSING_SCOPE"
        else:
            read_reason = "REAL_ACCOUNT_TEST_FAILED"

        draft_support = CapabilitySupport.CONDITIONAL
        draft_reason: str | None = "POLICY_REVIEW_REQUIRED"
        if not self.settings.wechat_default_thumb_media_id:
            draft_reason = "MISSING_MEDIA_ASSET"
        elif create_draft_probe:
            remote_id = await self.create_draft(
                {
                    "title": "CreatorOS 能力核验草稿",
                    "body": "<p>此草稿由 CreatorOS 在人工确认后创建，用于验证官方草稿接口。</p>",
                }
            )
            if remote_id:
                draft_support = CapabilitySupport.VERIFIED
                draft_reason = None

        return [
            CapabilitySnapshot(
                capability=CapabilityName.OWN_CONTENT_READ,
                support=read_support,
                source=CapabilitySource.OFFICIAL_API,
                verified_at=now,
                expires_at=expires_at,
                constraints={"account_type": "verified_service_account"},
                reason_code=read_reason,
            ),
            CapabilitySnapshot(
                capability=CapabilityName.DRAFT_CREATE,
                support=draft_support,
                source=CapabilitySource.OFFICIAL_API,
                verified_at=now,
                expires_at=expires_at,
                constraints={
                    "requires_human_review": True,
                    "requires_thumb_media_id": True,
                },
                reason_code=draft_reason,
            ),
            self._manual_snapshot(now),
        ]

    async def create_draft(self, payload: dict[str, Any]) -> str:
        """使用已配置封面素材创建公众号草稿，不调用发表接口。"""

        if not self._has_credentials or not self.settings.wechat_default_thumb_media_id:
            raise WeChatConnectorError("公众号凭证或默认封面素材未配置")
        token = await self._get_access_token()
        response = await self.client.post(
            f"{self.api_base}/cgi-bin/draft/add",
            params={"access_token": token},
            json={
                "articles": [
                    {
                        "title": payload["title"],
                        "author": "CreatorOS",
                        "digest": payload.get("digest", "由 CreatorOS 生成并经人工审核"),
                        "content": payload["body"],
                        "thumb_media_id": self.settings.wechat_default_thumb_media_id,
                        "need_open_comment": 0,
                        "only_fans_can_comment": 0,
                    }
                ]
            },
        )
        data = self._safe_json(response)
        remote_id = data.get("media_id")
        if not response.is_success or not remote_id:
            raise WeChatConnectorError(self._safe_error(data, "公众号草稿创建失败"))
        return str(remote_id)

    async def draft_exists(self, remote_id: str) -> bool:
        """通过官方草稿列表核对不确定提交是否已存在。"""

        token = await self._get_access_token()
        response = await self.client.post(
            f"{self.api_base}/cgi-bin/draft/batchget",
            params={"access_token": token},
            json={"offset": 0, "count": 20, "no_content": 1},
        )
        data = self._safe_json(response)
        if not response.is_success or "errcode" in data:
            raise WeChatConnectorError(self._safe_error(data, "公众号草稿核对失败"))
        return any(item.get("media_id") == remote_id for item in data.get("item", []))

    @property
    def _has_credentials(self) -> bool:
        """检查凭证槽位是否完整，但绝不返回或记录凭证内容。"""

        return bool(
            self.settings.wechat_official_app_id and self.settings.wechat_official_app_secret
        )

    async def _get_access_token(self) -> str:
        """从官方接口换取短期 Access Token，并仅在当前调用栈使用。"""

        response = await self.client.get(
            f"{self.api_base}/cgi-bin/token",
            params={
                "grant_type": "client_credential",
                "appid": self.settings.wechat_official_app_id,
                "secret": self.settings.wechat_official_app_secret,
            },
        )
        data = self._safe_json(response)
        token = data.get("access_token")
        if not response.is_success or not token:
            raise WeChatConnectorError(self._safe_error(data, "公众号凭证验证失败"))
        return str(token)

    def _conditional_snapshots(self, now, reason_code: str) -> list[CapabilitySnapshot]:
        """在缺少真实凭证时返回诚实的条件能力，不伪造 verified。"""

        return [
            CapabilitySnapshot(
                capability=CapabilityName.OWN_CONTENT_READ,
                support=CapabilitySupport.CONDITIONAL,
                source=CapabilitySource.OFFICIAL_API,
                verified_at=now,
                reason_code=reason_code,
            ),
            CapabilitySnapshot(
                capability=CapabilityName.DRAFT_CREATE,
                support=CapabilitySupport.CONDITIONAL,
                source=CapabilitySource.OFFICIAL_API,
                verified_at=now,
                constraints={"requires_human_review": True},
                reason_code=reason_code,
            ),
            self._manual_snapshot(now),
        ]

    @staticmethod
    def _manual_snapshot(now) -> CapabilitySnapshot:
        """所有平台始终保留明确标注的人工导入和交接能力。"""

        return CapabilitySnapshot(
            capability=CapabilityName.MANUAL_EXPORT_IMPORT,
            support=CapabilitySupport.MANUAL,
            source=CapabilitySource.MANUAL_HANDOFF,
            verified_at=now,
        )

    @staticmethod
    def _safe_json(response: httpx.Response) -> dict[str, Any]:
        """解析官方 JSON；无效响应仅返回脱敏错误结构。"""

        try:
            data = response.json()
        except ValueError as exc:
            raise WeChatConnectorError("公众号返回了无法解析的响应") from exc
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _safe_error(data: dict[str, Any], fallback: str) -> str:
        """只暴露官方错误码和非敏感消息，避免泄漏请求参数。"""

        code = data.get("errcode")
        message = data.get("errmsg")
        return f"{fallback}（errcode={code}, errmsg={message}）"
