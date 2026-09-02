"""Agent Runtime 数据库 Schema 测试。"""

from sqlalchemy import UniqueConstraint

from creatoros.infrastructure.database import Base


def test_agent_runtime_tables_have_workspace_boundary() -> None:
    """所有 Runtime 表都必须携带工作空间租户边界。"""

    table_names = {
        "agent_runs",
        "agent_tool_calls",
        "agent_artifacts",
        "agent_checkpoints",
        "agent_events",
    }

    assert table_names <= set(Base.metadata.tables)
    for table_name in table_names:
        assert "workspace_id" in Base.metadata.tables[table_name].columns


def test_checkpoint_event_and_tool_constraints_are_declared() -> None:
    """恢复版本、事件顺序和 Tool 幂等键必须由数据库唯一约束保护。"""

    expected = {
        "agent_checkpoints": "uq_agent_checkpoint_version",
        "agent_events": "uq_agent_event_sequence",
        "agent_tool_calls": "uq_agent_tool_call_idempotency",
    }

    for table_name, constraint_name in expected.items():
        constraints = {
            item.name
            for item in Base.metadata.tables[table_name].constraints
            if isinstance(item, UniqueConstraint)
        }
        assert constraint_name in constraints
