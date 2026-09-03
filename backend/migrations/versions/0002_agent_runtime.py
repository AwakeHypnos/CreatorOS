"""创建可恢复 Agent Runtime 的状态、checkpoint 与 Trace 表。

Revision ID: 0002_agent_runtime
Revises: 0001
Create Date: 2026-09-02
"""

from alembic import op

from creatoros.infrastructure.database import (
    AgentArtifactModel,
    AgentCheckpointModel,
    AgentEventRecordModel,
    AgentRunModel,
    AgentToolCallModel,
)

revision = "0002_agent_runtime"
down_revision = "0001"
branch_labels = None
depends_on = None

AGENT_TABLES = (
    AgentRunModel.__table__,
    AgentToolCallModel.__table__,
    AgentArtifactModel.__table__,
    AgentCheckpointModel.__table__,
    AgentEventRecordModel.__table__,
)


def upgrade() -> None:
    """创建 Runtime 表，并在 PostgreSQL 上启用工作空间 RLS。"""

    bind = op.get_bind()
    for table in AGENT_TABLES:
        table.create(bind=bind, checkfirst=True)
    if bind.dialect.name != "postgresql":
        return
    for table in AGENT_TABLES:
        table_name = table.name
        op.execute(f'ALTER TABLE "{table_name}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table_name}" FORCE ROW LEVEL SECURITY')
        op.execute(f'DROP POLICY IF EXISTS workspace_isolation ON "{table_name}"')
        op.execute(
            f'CREATE POLICY workspace_isolation ON "{table_name}" '
            "USING (workspace_id = current_setting('app.current_workspace_id', true)) "
            "WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true))"
        )


def downgrade() -> None:
    """仅用于本地回退，按依赖逆序删除 Runtime 表。"""

    bind = op.get_bind()
    for table in reversed(AGENT_TABLES):
        table.drop(bind=bind, checkfirst=True)
