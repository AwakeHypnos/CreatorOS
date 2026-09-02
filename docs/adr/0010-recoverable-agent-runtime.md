# ADR-0010：可恢复 Agent Runtime 与 LangGraph 对照边界

- 状态：Accepted
- 日期：2026-09-02
- 决策人：CreatorOS 项目组

## 背景

当前纵向 MVP 在单次应用服务调用中完成上下文加载、模型生成、结构校验和结果保存。该方式无法在 Worker 崩溃、模型超时或 Tool 失败后从已完成步骤恢复，也无法为 Trace、预算控制和故障复盘提供逐步证据。

CreatorOS 需要保留对编排框架的替换能力，并遵守以下既有边界：领域层不依赖模型 SDK、数据库或 Web 框架；Agent 只能调用应用层 Tool；发布、删除、导出和策略记忆更新仍由确定性应用服务和人工确认控制。

## 决策

- 以 CreatorOS 自有的 `AgentState`、`AgentEvent`、`ToolCall` 和 `Artifact` 作为稳定领域契约。
- 实现最小 step-based runtime 作为产品默认执行内核。每个步骤只接收当前状态和受控端口，返回状态变更、事件、Tool 调用或 Artifact 引用。
- 每个步骤完成后，在同一持久化边界内保存递增版本的 checkpoint 和事件；恢复时从最后一个完整 checkpoint 继续，不重放已经确认完成的步骤。
- timeout、cancel、retry 和 budget 由确定性 runtime 策略控制。Tool 调用携带幂等键，重试不得绕过权限、人工确认或发布状态核对。
- `AgentEvent` 是 Trace 的事实来源。Prompt、模型配置、Tool、证据、耗时、Token、成本和错误只通过脱敏后的结构化字段进入 Trace。
- LangGraph 作为独立适配器和对照实现，只消费相同领域契约、应用 Tool 端口和 checkpoint 语义；业务服务不得依赖 LangGraph 类型或存储格式。
- 自研 runtime 与 LangGraph 对照实现共享一组契约测试和故障场景，用恢复结果、事件序列、预算执行和开销指标进行比较。

## 备选方案

- 直接以 LangGraph 状态和 checkpoint 作为产品契约：开发更快，但业务状态、迁移成本和恢复语义会绑定单一框架。
- 继续扩展单次应用服务调用：改动较小，但无法提供可靠恢复、逐步预算和完整 Trace。
- 一开始建设通用分布式工作流平台：扩展性更强，但明显超出当前模块化单体和 MVP 范围。

## 影响

- 需要新增 runtime 领域类型、执行端口、checkpoint/event 持久化、恢复 API 和 Trace 页面。
- 现有 `VerticalMVPService` 将按小步迁移为步骤定义；迁移期间旧入口保持可用，避免扩大首批变更范围。
- checkpoint Schema 必须显式版本化，领域事件保持追加写，敏感字段在写入前完成脱敏。
- LangGraph 依赖只允许出现在对照适配器及其测试中；移除该依赖不能影响自研 runtime。
- 后续上下文、记忆和多 Agent 委托必须通过领域契约扩展，不共享框架私有上下文对象。
