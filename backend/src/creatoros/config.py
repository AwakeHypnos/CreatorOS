"""CreatorOS 运行配置。"""

from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """集中声明运行配置，避免业务代码直接读取环境变量。"""

    model_config = SettingsConfigDict(
        env_prefix="CREATOROS_",
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
    )

    environment: str = Field(
        default="development",
        validation_alias=AliasChoices("CREATOROS_ENV", "CREATOROS_ENVIRONMENT"),
    )
    database_url: str = "sqlite:///./.data/creatoros.db"
    redis_url: str = "redis://localhost:6379/0"
    cors_origins: str = "http://localhost:3000"
    demo_admin_token: str = ""
    llm_provider: str = "fixture"
    openai_api_key: str = Field(default="", validation_alias="OPENAI_API_KEY")
    openai_base_url: str = Field(
        default="https://api.openai.com/v1", validation_alias="OPENAI_BASE_URL"
    )
    openai_model: str = Field(default="gpt-5-mini", validation_alias="OPENAI_MODEL")
    wechat_official_app_id: str = Field(default="", validation_alias="WECHAT_OFFICIAL_APP_ID")
    wechat_official_app_secret: str = Field(
        default="", validation_alias="WECHAT_OFFICIAL_APP_SECRET"
    )
    wechat_default_thumb_media_id: str = Field(
        default="", validation_alias="WECHAT_DEFAULT_THUMB_MEDIA_ID"
    )

    @property
    def cors_origin_list(self) -> list[str]:
        """把逗号分隔的来源配置转换为可直接交给 CORS 的列表。"""

        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    """返回进程级缓存配置，确保所有入口使用同一份设置。"""

    return Settings()
