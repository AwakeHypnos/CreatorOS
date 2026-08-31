"""CreatorOS `/api/v1` 的稳定请求 Schema。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, HttpUrl, model_validator

from creatoros.domain.models import AccountLookupMethod, DataSourceType


class AccountIntelligenceLookupInput(BaseModel):
    """按平台和名称或主页链接查询账号情报。"""

    platform: Literal["douyin", "xiaohongshu", "wechat_official"]
    query: str = Field(min_length=2, max_length=1000)
    methods: list[AccountLookupMethod] = Field(
        default_factory=lambda: [
            AccountLookupMethod.OFFICIAL_API,
            AccountLookupMethod.LICENSED_API,
            AccountLookupMethod.PUBLIC_WEB,
            AccountLookupMethod.AUTHENTICATED_WEB,
        ],
        min_length=1,
        max_length=4,
    )

    @model_validator(mode="after")
    def normalize_lookup(self) -> "AccountIntelligenceLookupInput":
        """清理查询文本并保持来源顺序唯一。"""

        self.query = self.query.strip()
        if len(self.query) < 2:
            raise ValueError("账号名称或主页链接不能为空")
        self.methods = list(dict.fromkeys(self.methods))
        return self


class ProfileInput(BaseModel):
    """创建或更新创作者画像的请求。"""

    goals: str = Field(min_length=3, max_length=2000)
    skills: list[str] = Field(min_length=1, max_length=20)
    resources: list[str] = Field(default_factory=list, max_length=20)
    audience: str = Field(min_length=2, max_length=1000)
    weekly_hours: int = Field(ge=1, le=80)


class EvidenceInput(BaseModel):
    """导入单条外部证据的请求。"""

    title: str = Field(min_length=1, max_length=300)
    content: str = Field(min_length=1, max_length=20000)
    source_type: DataSourceType
    source_id: str = Field(min_length=1, max_length=500)
    observed_at: datetime
    confidence: str = Field(default="medium", pattern="^(low|medium|high)$")
    raw_batch_id: str | None = None

    @model_validator(mode="after")
    def validate_user_claim(self) -> "EvidenceInput":
        """禁止普通导入接口把用户文件伪装成官方 API 数据。"""

        if self.source_type in {
            DataSourceType.OFFICIAL_API,
            DataSourceType.PUBLIC_WEB,
            DataSourceType.AUTHENTICATED_WEB,
        }:
            raise ValueError("自动采集来源只能由真实连接器写入")
        return self


class ContentEditInput(BaseModel):
    """创建新内容版本并声明锁定段落的请求。"""

    canonical_text: str = Field(min_length=1, max_length=50000)
    locked_sections: list[str] = Field(default_factory=list, max_length=100)


class PublicationPlanInput(BaseModel):
    """创建目标平台发布计划的请求。"""

    content_item_id: str
    platform: str
    account_id: str = "demo-account"


class ApprovalInput(BaseModel):
    """发布计划的人工批准请求。"""

    actor_id: str = Field(default="demo-admin", min_length=1, max_length=128)


class CapabilityVerificationInput(BaseModel):
    """公众号真实能力核验请求。"""

    create_draft_probe: bool = False
    confirm_external_write: bool = False

    @model_validator(mode="after")
    def validate_probe_confirmation(self) -> "CapabilityVerificationInput":
        """创建测试草稿属于外部写入，必须收到显式确认。"""

        if self.create_draft_probe and not self.confirm_external_write:
            raise ValueError("创建测试草稿前必须显式确认外部写入")
        return self


class MetricInput(BaseModel):
    """导入单条平台原始指标的请求。"""

    account_id: str = Field(min_length=1, max_length=128)
    content_id: str | None = None
    platform: str
    metric_name: str = Field(min_length=1, max_length=128)
    metric_value: float
    source_type: DataSourceType
    source_id: str = Field(min_length=1, max_length=500)
    observed_at: datetime
    raw_batch_id: str | None = None

    @model_validator(mode="after")
    def validate_metric_claim(self) -> "MetricInput":
        """禁止人工指标导入伪装成连接器写入。"""

        if self.source_type in {
            DataSourceType.OFFICIAL_API,
            DataSourceType.PUBLIC_WEB,
            DataSourceType.AUTHENTICATED_WEB,
        }:
            raise ValueError("自动采集指标只能由真实连接器写入")
        return self


class ReviewInput(BaseModel):
    """创建内容表现复盘的请求。"""

    metric_name: str = Field(min_length=1, max_length=128)


class StrategyMemoryInput(BaseModel):
    """根据复盘提出待确认策略记忆的请求。"""

    content: str = Field(min_length=1, max_length=5000)
    evidence_ids: list[str] = Field(min_length=1)


class StrategyMemoryDecision(BaseModel):
    """确认或撤销策略记忆的请求。"""

    confirmed: bool


class ManualPublicationResultInput(BaseModel):
    """人工发布完成后的公开结果回填请求。"""

    public_url: HttpUrl
