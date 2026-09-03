"""增加账号情报快照表。

Revision ID: 0002
Revises: 0001
Create Date: 2026-08-31
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建账号情报快照并复用现有工作空间隔离策略。"""

    bind = op.get_bind()
    if sa.inspect(bind).has_table("account_intelligence_snapshots"):
        return
    op.create_table(
        "account_intelligence_snapshots",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("workspace_id", sa.String(length=64), sa.ForeignKey("workspaces.id")),
        sa.Column("platform", sa.String(length=64), nullable=False),
        sa.Column("query", sa.String(length=500), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("account_id", sa.String(length=255), nullable=True),
        sa.Column("account_name", sa.String(length=300), nullable=True),
        sa.Column("profile_url", sa.String(length=1000), nullable=True),
        sa.Column("avatar_url", sa.String(length=1000), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("follower_count", sa.Integer(), nullable=True),
        sa.Column("work_count", sa.Integer(), nullable=True),
        sa.Column("pinned_content_json", sa.JSON(), nullable=True),
        sa.Column("top_liked_content_json", sa.JSON(), nullable=True),
        sa.Column("shop_json", sa.JSON(), nullable=True),
        sa.Column("products_json", sa.JSON(), nullable=False),
        sa.Column("field_sources_json", sa.JSON(), nullable=False),
        sa.Column("source_records_json", sa.JSON(), nullable=False),
        sa.Column("missing_fields", sa.JSON(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_account_intelligence_snapshots_workspace_id",
        "account_intelligence_snapshots",
        ["workspace_id"],
    )
    op.create_index(
        "ix_account_intelligence_snapshots_platform",
        "account_intelligence_snapshots",
        ["platform"],
    )
    op.create_index(
        "ix_account_intelligence_snapshots_account_id",
        "account_intelligence_snapshots",
        ["account_id"],
    )
    op.create_index(
        "ix_account_intelligence_snapshots_observed_at",
        "account_intelligence_snapshots",
        ["observed_at"],
    )
    if bind.dialect.name == "postgresql":
        op.execute('ALTER TABLE "account_intelligence_snapshots" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "account_intelligence_snapshots" FORCE ROW LEVEL SECURITY')
        op.execute(
            'CREATE POLICY workspace_isolation ON "account_intelligence_snapshots" '
            "USING (workspace_id = current_setting('app.current_workspace_id', true)) "
            "WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true))"
        )


def downgrade() -> None:
    """删除账号情报快照表。"""

    op.drop_table("account_intelligence_snapshots")
