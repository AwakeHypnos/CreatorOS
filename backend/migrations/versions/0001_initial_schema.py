"""创建纵向 MVP 基础表和 PostgreSQL 租户隔离策略。

Revision ID: 0001
Revises:
Create Date: 2026-08-28
"""

from alembic import op

from creatoros.infrastructure.database import Base

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TENANT_TABLES = tuple(
    table.name for table in Base.metadata.sorted_tables if "workspace_id" in table.columns
)


def upgrade() -> None:
    """创建首版表，并在 PostgreSQL 上启用工作空间 RLS。"""

    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)
    if bind.dialect.name != "postgresql":
        return
    op.execute(
        "DO $$ BEGIN "
        "IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'creatoros_app') THEN "
        "GRANT USAGE ON SCHEMA public TO creatoros_app; "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO creatoros_app; "
        "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO creatoros_app; "
        "END IF; END $$"
    )
    for table_name in TENANT_TABLES:
        op.execute(f'ALTER TABLE "{table_name}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table_name}" FORCE ROW LEVEL SECURITY')
        op.execute(
            f'CREATE POLICY workspace_isolation ON "{table_name}" '
            "USING (workspace_id = current_setting('app.current_workspace_id', true)) "
            "WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true))"
        )


def downgrade() -> None:
    """仅用于本地回退，删除首版全部业务表。"""

    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind)
