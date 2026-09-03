"""创建 PostgreSQL FTS 与 pgvector 混合检索 Schema。

Revision ID: 0003
Revises: 0002_agent_runtime
Create Date: 2026-09-03
"""

from alembic import op

from creatoros.infrastructure.context_database import context_chunks

revision = "0003"
down_revision = "0002_agent_runtime"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建 Context Chunk 表、两路索引、权限和工作空间 RLS。"""

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    context_chunks.create(bind=bind, checkfirst=True)
    if bind.dialect.name != "postgresql":
        return
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_context_chunks_fts "
        "ON context_chunks USING gin "
        "(to_tsvector('simple', search_document))"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_context_chunks_embedding_hnsw "
        "ON context_chunks USING hnsw (embedding vector_cosine_ops)"
    )
    op.execute(
        "DO $$ BEGIN "
        "IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'creatoros_app') THEN "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON context_chunks TO creatoros_app; "
        "END IF; END $$"
    )
    op.execute("ALTER TABLE context_chunks ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE context_chunks FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS workspace_isolation ON context_chunks")
    op.execute(
        "CREATE POLICY workspace_isolation ON context_chunks "
        "USING (workspace_id = current_setting('app.current_workspace_id', true)) "
        "WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true))"
    )


def downgrade() -> None:
    """删除 Context Chunk 表及其关联索引和策略。"""

    context_chunks.drop(bind=op.get_bind(), checkfirst=True)
