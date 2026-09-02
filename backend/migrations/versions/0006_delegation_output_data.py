"""为子 Agent 结果增加结构化输出数据。

Revision ID: 0006
Revises: 0005
Create Date: 2026-09-03
"""

import sqlalchemy as sa
from alembic import op

from creatoros.infrastructure.database import AgentDelegationResultModel

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """增加可由下游子 Agent 按引用解析的版本化 JSON 输出。"""

    bind = op.get_bind()
    columns = {
        column["name"]
        for column in sa.inspect(bind).get_columns(AgentDelegationResultModel.__tablename__)
    }
    if "output_json" not in columns:
        op.add_column(
            AgentDelegationResultModel.__tablename__,
            sa.Column(
                "output_json",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'"),
            ),
        )


def downgrade() -> None:
    """仅用于本地回退，删除委托结构化输出字段。"""

    bind = op.get_bind()
    columns = {
        column["name"]
        for column in sa.inspect(bind).get_columns(AgentDelegationResultModel.__tablename__)
    }
    if "output_json" in columns:
        op.drop_column(AgentDelegationResultModel.__tablename__, "output_json")
