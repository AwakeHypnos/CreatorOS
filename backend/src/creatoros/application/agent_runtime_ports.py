"""Agent Runtime 与持久化基础设施之间的应用端口。"""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from creatoros.domain.agent_runtime import AgentEvent, AgentState, Artifact, ToolCall


class CheckpointConflictError(RuntimeError):
    """表示 checkpoint 版本与数据库当前版本发生并发冲突。"""


class AgentRuntimeStore(Protocol):
    """定义 Runtime 可依赖的原子状态与 Trace 存储能力。"""

    def create_run(self, state: AgentState, event: AgentEvent) -> None:
        """原子创建 Run、版本 0 checkpoint 和首个事件。"""

        ...

    def load_state(self, run_id: str) -> AgentState:
        """加载当前租户 Run 的最新完整 checkpoint。"""

        ...

    def list_states(self, limit: int = 20) -> list[AgentState]:
        """按更新时间倒序返回当前租户的 Run 状态。"""

        ...

    def save_checkpoint(
        self,
        state: AgentState,
        events: Sequence[AgentEvent],
        *,
        tool_calls: Sequence[ToolCall] = (),
        artifacts: Sequence[Artifact] = (),
    ) -> None:
        """原子保存下一版本 checkpoint 及其关联 Trace 事实。"""

        ...

    def append_events(self, run_id: str, events: Sequence[AgentEvent]) -> None:
        """在不推进 checkpoint 时追加严格有序的 Trace 事件。"""

        ...

    def request_cancel(self, run_id: str, requested_at: datetime) -> None:
        """持久化取消请求，供步骤边界确定性处理。"""

        ...

    def list_events(self, run_id: str) -> list[AgentEvent]:
        """按顺序返回 Run 的完整事件流。"""

        ...

    def list_tool_calls(self, run_id: str) -> list[ToolCall]:
        """返回 Run 的 Tool 调用记录。"""

        ...

    def list_artifacts(self, run_id: str) -> list[Artifact]:
        """返回 Run 生成的 Artifact 引用。"""

        ...
