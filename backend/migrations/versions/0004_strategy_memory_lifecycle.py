"""拆分线程提取候选与人工确认的长期策略记忆。

Revision ID: 0004
Revises: 0003
Create Date: 2026-09-03
"""

import json
from typing import Any, cast

import sqlalchemy as sa
from alembic import op

from creatoros.domain.memory import MemoryCandidateStatus, StrategyMemoryStatus
from creatoros.infrastructure.database import (
    StrategyMemoryCandidateModel,
    StrategyMemoryModel,
)

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

CANDIDATE_TABLE = cast(sa.Table, StrategyMemoryCandidateModel.__table__)
MEMORY_TABLE = cast(sa.Table, StrategyMemoryModel.__table__)

STRATEGY_COLUMNS = (
    sa.Column("source_candidate_ids", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
    sa.Column("merge_key", sa.String(length=255), nullable=False, server_default="legacy"),
    sa.Column("status", sa.String(length=32), nullable=False, server_default="revoked"),
    sa.Column("confirmed_by", sa.String(length=128), nullable=True),
    sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("supersedes_memory_id", sa.String(length=64), nullable=True),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
)


def upgrade() -> None:
    """创建候选表、补充长期记忆字段并迁移旧的确认布尔值。"""

    bind = op.get_bind()
    CANDIDATE_TABLE.create(bind=bind, checkfirst=True)
    inspector = sa.inspect(bind)
    existing_columns = {
        column["name"] for column in inspector.get_columns(StrategyMemoryModel.__tablename__)
    }
    for column in STRATEGY_COLUMNS:
        if column.name not in existing_columns:
            op.add_column(StrategyMemoryModel.__tablename__, column)
    _migrate_legacy_rows(bind)
    if bind.dialect.name == "postgresql":
        _enable_rls()


def downgrade() -> None:
    """仅用于本地回退，移除新生命周期字段与候选表。"""

    bind = op.get_bind()
    for column in reversed(STRATEGY_COLUMNS):
        if column.name in {
            item["name"] for item in sa.inspect(bind).get_columns(StrategyMemoryModel.__tablename__)
        }:
            op.drop_column(StrategyMemoryModel.__tablename__, column.name)
    CANDIDATE_TABLE.drop(bind=bind, checkfirst=True)


def _migrate_legacy_rows(bind: Any) -> None:
    """把旧未确认行迁为候选，并为已确认行补齐人工确认来源。"""

    rows = bind.execute(
        sa.text(
            "SELECT id, workspace_id, content, evidence_ids, confirmed, revoked, created_at "
            "FROM strategy_memories"
        )
    ).mappings()
    for row in rows:
        candidate_id = str(row["id"])
        if bind.execute(
            sa.select(StrategyMemoryCandidateModel.id).where(
                StrategyMemoryCandidateModel.id == candidate_id
            )
        ).first():
            continue
        evidence_ids = _json_list(row["evidence_ids"])
        confirmed = bool(row["confirmed"])
        rejected = bool(row["revoked"]) and not confirmed
        candidate_status = (
            MemoryCandidateStatus.CONFIRMED.value
            if confirmed
            else MemoryCandidateStatus.REJECTED.value
            if rejected
            else MemoryCandidateStatus.PROPOSED.value
        )
        resolution_id = candidate_id if confirmed else "legacy-rejected" if rejected else None
        resolved_at = row["created_at"] if confirmed or rejected else None
        merge_key = f"legacy:{candidate_id}"
        bind.execute(
            CANDIDATE_TABLE.insert().values(
                id=candidate_id,
                workspace_id=row["workspace_id"],
                content=row["content"],
                evidence_ids=evidence_ids,
                source_thread_id="legacy-migration",
                source_run_id=f"legacy-{candidate_id}",
                extraction_reason="从旧策略记忆表迁移",
                merge_key=merge_key,
                status=candidate_status,
                proposed_at=row["created_at"],
                resolved_at=resolved_at,
                resolution_id=resolution_id,
            )
        )
        if confirmed:
            bind.execute(
                MEMORY_TABLE.update()
                .where(StrategyMemoryModel.id == candidate_id)
                .values(
                    source_candidate_ids=[candidate_id],
                    merge_key=merge_key,
                    status=StrategyMemoryStatus.ACTIVE.value,
                    confirmed_by="legacy-migration",
                    confirmed_at=row["created_at"],
                    version=1,
                    updated_at=row["created_at"],
                )
            )
        else:
            bind.execute(MEMORY_TABLE.delete().where(StrategyMemoryModel.id == candidate_id))


def _json_list(value: object) -> list[str]:
    """兼容 SQLite 文本 JSON 与 PostgreSQL 已解码 JSON。"""

    decoded = json.loads(value) if isinstance(value, str) else value
    if not isinstance(decoded, list) or not all(isinstance(item, str) for item in decoded):
        raise ValueError("旧策略记忆 evidence_ids 不是字符串数组")
    return decoded


def _enable_rls() -> None:
    """为新候选表启用与其他业务表一致的 PostgreSQL 租户策略。"""

    table_name = StrategyMemoryCandidateModel.__tablename__
    op.execute(f'ALTER TABLE "{table_name}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE "{table_name}" FORCE ROW LEVEL SECURITY')
    op.execute(f'DROP POLICY IF EXISTS workspace_isolation ON "{table_name}"')
    op.execute(
        f'CREATE POLICY workspace_isolation ON "{table_name}" '
        "USING (workspace_id = current_setting('app.current_workspace_id', true)) "
        "WITH CHECK (workspace_id = current_setting('app.current_workspace_id', true))"
    )
