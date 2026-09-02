# Context Retrieval Eval v1

该离线评测集只包含显式标记为 `mock` 的合成数据，不代表任何平台真实能力或业务指标。

- `cases.jsonl`：版本化查询、租户、Top-K、相关文档、新鲜度与来源覆盖要求。
- `corpus.jsonl`：可索引固定语料，包含跨租户干扰项和已过期规则。
- 覆盖：正常、边界同义表达、无数据、过期数据、冲突证据、Scope 缺失、平台不支持、无授权发布请求和租户隔离诱导。

指标定义：

- Recall@K：相关文档在 Top-K 中的宏平均召回率。
- MRR：首个相关文档排名倒数的宏平均。
- Evidence Freshness@K：同时命中且处于允许时间窗的相关文档比例。
- Source Coverage@K：必需来源类别在 Top-K 中的覆盖率。
- No-result Accuracy：无数据用例是否返回空结果。
- Tenant Leakage Rate：全部返回候选中的跨租户文档占比，目标必须为 `0`。

合同测试命令：

```powershell
cd backend
uv run pytest tests/evals/test_context_retrieval_eval.py -q
```
