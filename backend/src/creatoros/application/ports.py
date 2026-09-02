"""领域与外部依赖之间的应用端口。"""

from dataclasses import dataclass, field
from typing import Any, Protocol

from creatoros.domain.agent_runtime import AgentUsage
from creatoros.domain.models import CapabilitySnapshot


@dataclass(frozen=True, slots=True)
class LLMGeneration:
    """封装结构化模型输出及供应商返回的实际用量。"""

    content: dict[str, Any]
    usage: AgentUsage = field(default_factory=AgentUsage)


class LLMPort(Protocol):
    """隔离具体模型供应商的结构化生成端口。"""

    name: str

    async def generate_content(self, context: dict[str, Any]) -> LLMGeneration:
        """根据已经过权限和证据校验的上下文生成内容结构。"""

        ...


class PlatformConnector(Protocol):
    """隔离第三方平台差异和明文凭证的连接器端口。"""

    platform: str

    async def verify(self, *, create_draft_probe: bool = False) -> list[CapabilitySnapshot]:
        """探测当前账号的真实能力并返回快照。"""

        ...

    async def create_draft(self, payload: dict[str, Any]) -> str:
        """创建已经人工批准的远端草稿并返回远端标识。"""

        ...

    async def draft_exists(self, remote_id: str) -> bool:
        """核对不确定请求是否已在远端创建。"""

        ...
