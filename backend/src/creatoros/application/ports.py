"""领域与外部依赖之间的应用端口。"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from creatoros.domain.agent_runtime import AgentUsage
from creatoros.domain.models import AccountLookupMethod, AccountSourceResult, CapabilitySnapshot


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


class VerticalMVPRepository(Protocol):
    """声明纵向工作流可使用的租户仓储能力。"""

    workspace_id: str

    def get_profile(self) -> Any:
        """读取当前工作空间画像。"""

        ...

    def list_evidence(self) -> Sequence[Any]:
        """读取当前工作空间的证据快照来源。"""

        ...

    def create_content_bundle(
        self,
        topic: str,
        canonical_text: str,
        fact_list: list[str],
        variants: dict[str, dict[str, Any]],
        risk_status: str,
        risk_items: list[dict[str, Any]],
        *,
        content_id: str | None = None,
    ) -> Any:
        """幂等保存内容聚合并返回其标识。"""

        ...

    def enqueue_memory_extraction(self, run_id: str, thread_id: str) -> None:
        """幂等登记完成线程的后台记忆候选提取任务。"""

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


class AccountIntelligenceSource(Protocol):
    """隔离许可 API、公开网页和受控登录态采集的来源端口。"""

    method: AccountLookupMethod

    def supports(self, platform: str, query: str) -> bool:
        """判断当前来源是否能够处理目标平台与查询值。"""

        ...

    async def fetch(self, platform: str, query: str) -> AccountSourceResult:
        """读取单一来源并返回不含明文凭证的标准化结果。"""

        ...
