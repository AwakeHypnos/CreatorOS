"""长期策略记忆与线程候选分表 Schema 测试。"""

from sqlalchemy import UniqueConstraint, create_engine, inspect

from creatoros.infrastructure.database import (
    Base,
    StrategyMemoryCandidateModel,
    StrategyMemoryModel,
)


def test_memory_candidate_schema_keeps_thread_and_resolution_lineage() -> None:
    """候选表必须保存来源线程、Run、合并键、过期和解析事实。"""

    columns = set(StrategyMemoryCandidateModel.__table__.columns.keys())
    constraint_names = {
        constraint.name for constraint in StrategyMemoryCandidateModel.__table__.constraints
    }

    assert {
        "workspace_id",
        "content",
        "evidence_ids",
        "source_thread_id",
        "source_run_id",
        "extraction_reason",
        "merge_key",
        "status",
        "proposed_at",
        "expires_at",
        "resolved_at",
        "resolution_id",
    } <= columns
    assert "uq_memory_candidate_run_merge_key" in constraint_names
    assert any(
        isinstance(constraint, UniqueConstraint)
        for constraint in StrategyMemoryCandidateModel.__table__.constraints
    )


def test_strategy_memory_schema_requires_confirmation_and_version_lineage() -> None:
    """长期记忆表必须独立保存确认、版本、替代和过期字段。"""

    columns = set(StrategyMemoryModel.__table__.columns.keys())

    assert {
        "source_candidate_ids",
        "merge_key",
        "status",
        "confirmed_by",
        "confirmed_at",
        "version",
        "expires_at",
        "supersedes_memory_id",
        "updated_at",
    } <= columns


def test_memory_lifecycle_tables_can_be_created_in_sqlite_contract_database() -> None:
    """SQLite 合同测试必须能创建候选和长期记忆两张独立表。"""

    engine = create_engine("sqlite://")

    Base.metadata.create_all(engine)

    inspector = inspect(engine)
    assert inspector.has_table("strategy_memory_candidates")
    assert inspector.has_table("strategy_memories")
