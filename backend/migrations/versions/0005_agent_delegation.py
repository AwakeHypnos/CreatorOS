"""创建受控子 Agent 委托任务与结果表。

Revision ID: 0005
Revises: 0004
Create Date: 2026-09-03
"""

from typing import cast

import sqlalchemy as sa
from alembic import op

from creatoros.infrastructure.database import (
    AgentDelegationResultModel,
    AgentDelegationTaskModel,
)

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

DELEGATION_TABLES = (
    cast(sa.Table, AgentDelegationTaskModel.__table__),
    cast(sa.Table, AgentDelegationResultModel.__table__),
)


def upgrade() -> None:
    """创建委托表并启用与父 Runtime 一致的工作空间 RLS。"""

    bind = op.get_bind()
    for table in DELEGATION_TABLES:
        table.create(bind=bind, checkfirst=True)
    if bind.dialect.name != "postgresql":
        return
    for table in DELEGATION_TABLES:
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
    """仅用于本地回退，按外键依赖逆序删除委托表。"""

    bind = op.get_bind()
    for table in reversed(DELEGATION_TABLES):
        table.drop(bind=bind, checkfirst=True)
