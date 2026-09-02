# Changelog

本项目的显著变更记录在此文件。版本遵循语义化版本；Alpha 版本表示接口仍可能调整，且已知生产验证项尚未关闭。

## [0.2.0-alpha.1] - 2026-09-03

### Added

- 可恢复最小 Agent runtime：领域状态、事件、Tool 调用、Artifact、step loop、逐步 checkpoint，以及 timeout、cancel、retry、budget 控制。
- Agent Run/Trace API 与 Web Trace 页面，包含 Token 用量和敏感参数脱敏。
- LangGraph 对照适配器和双 runtime 契约比较测试。
- 可审计上下文契约、PostgreSQL FTS + pgvector 混合检索、context compaction、JIT retrieval 与版本化检索评测集。
- 线程外策略记忆候选、人工确认后的长期记忆，以及后台提取、精确合并和过期任务。
- 研究、创作、审核三段受控子 Agent 管线，使用授权引用传递结果，不共享完整上下文。
- 模型超时、Tool 重复调用、Worker 崩溃和脏检索结果故障注入套件。
- 可重复运行的 production evidence benchmark、原始结果和真实失败复盘。

### Changed

- 纵向 MVP 内容生成由单次调用迁移到可恢复 workflow version 3。
- 内容持久化增加幂等边界；模型用量成为 runtime budget 的确定性输入。
- 策略记忆写入改为“候选先行、人工确认后生效”。

### Database

- 新增迁移 `0002_agent_runtime` 至 `0006_delegation_output_data`，覆盖 runtime、混合检索、记忆生命周期和 Agent 委托。

### Verification

- 全量后端测试：141 passed，1 skipped。
- production evidence benchmark：3 个套件连续 5 轮全部通过，累计 65 个测试执行结果。
- 真实 PostgreSQL + pgvector 集成测试因本地环境未配置而跳过，保留为开放 Issue `COS-1`。

### Known limitations

- Alpha 版本未完成真实 PostgreSQL + pgvector CI 验证，也不是容量或高并发基准。
- 默认纵向 Agent 使用冻结输入回退检索器；生产部署必须注入 PostgreSQL 混合检索实现。
- 示例子 Agent 执行器是确定性实现，真实模型执行器仍需在同一委托协议下接入。

[0.2.0-alpha.1]: docs/releases/v0.2.0-alpha.1.md
