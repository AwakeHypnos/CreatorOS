"""汇合账号情报与 Agent Runtime 两条迁移链。

Revision ID: 0007_merge_heads
Revises: 0002, 0006
Create Date: 2026-09-03
"""

revision = "0007_merge_heads"
down_revision = ("0002", "0006")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """合并迁移头，不执行额外 Schema 变更。"""


def downgrade() -> None:
    """拆分迁移头，不回滚任一业务分支。"""
