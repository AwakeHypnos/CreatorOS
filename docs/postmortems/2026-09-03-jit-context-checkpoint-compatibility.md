# JIT 上下文接入失败复盘

## 摘要

| 项目 | 内容 |
| --- | --- |
| 日期 | 2026-09-03 |
| 等级 | P2，开发集成阻断，无生产用户影响 |
| 状态 | 已修复并加入回归测试 |
| 影响范围 | 纵向 Agent 在 `select_context` 步骤无法继续，API 返回失败，未生成或发布内容 |
| 发现方式 | JIT retrieval 接入后的定向单元测试与纵向 API 集成测试 |
| 修复提交 | `05f7e3c` |

这是一次真实开发失败，不是预先编写的故障注入。JIT retrieval 接入纵向 Agent 后，测试先后暴露 checkpoint 租户信息缺失和 SQLite 时间语义丢失两个问题。失败发生在副作用之前，因此没有错误内容或发布记录需要回滚。

## 事件经过

1. `select_context` 步骤最初尝试从 `AgentState.workspace_id` 读取租户，但领域状态没有该属性，测试抛出 `AttributeError`。
2. 将租户标识冻结到 `input_data` 后，升级前 checkpoint 仍不包含该字段，恢复执行会失败。
3. 增加服务端租户回退后，SQLite 读取的 `observed_at` 不再带时区，TTL 判断触发 offset-naive 与 offset-aware 时间比较错误。
4. 修复租户恢复和 UTC 归一化后，JIT 步骤、纵向工作流、API 和 LangGraph 对照测试通过。

## 根因

### 根因一：运行时状态与租户边界的职责没有显式连接

`AgentState` 是与 Web 和数据库无关的可恢复领域状态，没有 `workspace_id` 顶层字段；JIT 检索却必须在每次恢复时重建租户隔离查询。最初实现错误地假设领域状态天然携带租户属性，也没有先定义旧 checkpoint 的兼容策略。

### 根因二：开发数据库与领域时间契约不一致

领域对象要求所有时间均为 timezone-aware，PostgreSQL 路径使用带时区列；SQLite 测试环境即使声明 `timezone=True`，读取后仍可能返回无时区的 `datetime`。JIT TTL 判断把该值与 UTC 时间直接比较，导致运行时错误。

## 促成因素

- JIT retrieval 是在已有 workflow version 2 checkpoint 之上新增的步骤，输入快照升级路径此前没有专门测试。
- 时间契约在领域层有校验，但数据库边界没有统一的 UTC 恢复函数。
- runtime 的终止错误主要记录异常类型，首次 API 失败不能仅凭 Trace 直接定位完整上下文，诊断依赖测试栈。

## 修复

- 新运行在冻结输入中持久化 `workspace_id`，使 checkpoint 重放拥有稳定租户边界。
- `SelectContextStep` 接受由应用服务注入的租户作为旧 checkpoint 回退，但仍拒绝空白或不可恢复的租户。
- 证据时间在数据库边界按 UTC 恢复；ISO 8601 字符串缺少时区时显式视为 UTC。
- 增加“注入检索器替代冻结输入”“缺口未满足即失败”“旧 checkpoint 使用服务端租户恢复”等测试。
- workflow version 升级为 3，并同步 LangGraph 对照执行的 checkpoint 断言。

## 验证证据

- 定向回归：`backend/tests/unit/test_vertical_context_step.py`。
- 纵向验证：`backend/tests/integration/test_vertical_agent_workflow.py`、`backend/tests/integration/test_vertical_api.py`。
- 对照验证：`backend/tests/integration/test_vertical_langgraph_comparison.py`。
- 最终生产证据基准连续 5 轮全部通过，详见 `docs/benchmarks/CreatorOS-production-evidence-v1.md`。

## 后续行动

| 行动 | 状态 | 验收条件 |
| --- | --- | --- |
| 冻结并恢复 checkpoint 的 `workspace_id` | 已完成 | 新旧 checkpoint 均通过租户恢复测试 |
| SQLite 时间按 UTC 恢复 | 已完成 | TTL 和时间校验不再比较 naive/aware 时间 |
| JIT 失败路径纳入回归测试 | 已完成 | 缺口和租户兼容测试持续通过 |
| Trace 保存脱敏错误码与可诊断摘要 | 待办 | 不泄露敏感数据且无需测试栈即可定位步骤失败 |
| CI 增加真实 PostgreSQL + pgvector 作业 | 待办 | 不依赖 SQLite 的混合检索集成测试通过 |

## 经验

可恢复 workflow 的新步骤不仅要定义“当前状态需要什么”，还必须同时定义“该信息如何进入新 checkpoint、旧 checkpoint 如何恢复、存储往返是否保持领域语义”。租户和时间都属于恢复协议的一部分，不能只视为请求或数据库的附属字段。
