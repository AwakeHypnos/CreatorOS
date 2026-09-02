"""从版本化 JSONL 文件加载上下文检索评测集。"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from creatoros.application.context_retrieval_eval import (
    RetrievalEvalCase,
    RetrievalEvalDataset,
    RetrievalEvalDocument,
)
from creatoros.domain.context import ContextPriority, ContextSourceKind


def load_retrieval_eval_dataset(dataset_directory: Path) -> RetrievalEvalDataset:
    """加载 cases.jsonl 与 corpus.jsonl，并校验二者版本一致。"""

    case_version, case_records = _load_jsonl(dataset_directory / "cases.jsonl")
    corpus_version, corpus_records = _load_jsonl(dataset_directory / "corpus.jsonl")
    if case_version != corpus_version:
        raise ValueError("评测用例与语料版本不一致")
    return RetrievalEvalDataset(
        version=case_version,
        cases=tuple(_parse_case(record) for record in case_records),
        documents=tuple(_parse_document(record) for record in corpus_records),
    )


def _load_jsonl(path: Path) -> tuple[str, list[dict[str, Any]]]:
    """逐行读取 JSON 对象并要求文件内只使用一个数据集版本。"""

    if not path.is_file():
        raise FileNotFoundError(f"评测数据文件不存在: {path}")
    records: list[dict[str, Any]] = []
    versions: set[str] = set()
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw_line.strip():
            continue
        try:
            value = json.loads(raw_line)
        except json.JSONDecodeError as error:
            raise ValueError(f"{path.name}:{line_number} 不是合法 JSON") from error
        if not isinstance(value, dict):
            raise ValueError(f"{path.name}:{line_number} 必须是 JSON 对象")
        record = cast(dict[str, Any], value)
        version = _required_string(record, "dataset_version")
        versions.add(version)
        records.append(record)
    if not records:
        raise ValueError(f"评测数据文件为空: {path.name}")
    if len(versions) != 1:
        raise ValueError(f"{path.name} 包含多个数据集版本")
    return versions.pop(), records


def _parse_case(record: dict[str, Any]) -> RetrievalEvalCase:
    """把单条 JSON 用例转换为强类型评测契约。"""

    relevant_ids = _string_tuple(record, "relevant_item_ids")
    required_kinds = tuple(
        ContextSourceKind(value) for value in _string_tuple(record, "required_source_kinds")
    )
    return RetrievalEvalCase(
        id=_required_string(record, "id"),
        workspace_id=_required_string(record, "workspace_id"),
        query_text=_required_string(record, "query_text"),
        relevant_item_ids=relevant_ids,
        top_k=_required_int(record, "top_k"),
        observed_at=_parse_datetime(record, "observed_at"),
        expected_no_results=_optional_bool(record, "expected_no_results", False),
        max_relevant_age_seconds=_optional_int(record, "max_relevant_age_seconds"),
        required_source_kinds=required_kinds,
        tags=_string_tuple(record, "tags"),
    )


def _parse_document(record: dict[str, Any]) -> RetrievalEvalDocument:
    """把单条 JSON 语料转换为可索引评测文档。"""

    metadata = record.get("metadata", {})
    if not isinstance(metadata, dict):
        raise ValueError("metadata 必须是 JSON 对象")
    priority_name = _required_string(record, "priority").upper()
    try:
        priority = ContextPriority[priority_name]
    except KeyError as error:
        raise ValueError(f"未知 ContextPriority: {priority_name}") from error
    return RetrievalEvalDocument(
        id=_required_string(record, "id"),
        workspace_id=_required_string(record, "workspace_id"),
        content=_required_string(record, "content"),
        token_count=_required_int(record, "token_count"),
        source_kind=ContextSourceKind(_required_string(record, "source_kind")),
        source_id=_required_string(record, "source_id"),
        observed_at=_parse_datetime(record, "observed_at"),
        priority=priority,
        ttl_seconds=_optional_int(record, "ttl_seconds"),
        locator=_optional_string(record, "locator"),
        version=_optional_string(record, "version"),
        metadata=cast(dict[str, Any], metadata),
    )


def _parse_datetime(record: dict[str, Any], name: str) -> datetime:
    """解析 ISO 8601 时间，时区校验由应用契约完成。"""

    value = _required_string(record, name)
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _required_string(record: dict[str, Any], name: str) -> str:
    """读取非空字符串字段。"""

    value = record.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须是非空字符串")
    return value


def _optional_string(record: dict[str, Any], name: str) -> str | None:
    """读取可空字符串字段。"""

    value = record.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须是字符串或 null")
    return value


def _required_int(record: dict[str, Any], name: str) -> int:
    """读取必填整数并排除 bool。"""

    value = record.get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} 必须是整数")
    return value


def _optional_int(record: dict[str, Any], name: str) -> int | None:
    """读取可空整数并排除 bool。"""

    value = record.get(name)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} 必须是整数或 null")
    return value


def _optional_bool(record: dict[str, Any], name: str, default: bool) -> bool:
    """读取可选布尔字段。"""

    value = record.get(name, default)
    if not isinstance(value, bool):
        raise ValueError(f"{name} 必须是布尔值")
    return value


def _string_tuple(record: dict[str, Any], name: str) -> tuple[str, ...]:
    """读取字符串数组字段。"""

    value = record.get(name, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{name} 必须是字符串数组")
    return tuple(value)
