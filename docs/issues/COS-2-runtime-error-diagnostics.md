# COS-2：为 Agent Trace 增加可诊断且脱敏的错误摘要

| 字段 | 值 |
| --- | --- |
| 状态 | Open |
| 优先级 | Medium |
| 类型 | Observability |
| 发现日期 | 2026-09-03 |
| 关联复盘 | `2026-09-03-jit-context-checkpoint-compatibility` |

## 背景

JIT 上下文接入失败时，runtime 的终止状态主要保留异常类型。Trace 能确认失败步骤，但定位租户恢复或时间语义问题仍依赖测试栈。直接保存原始异常消息又可能泄露 Prompt、Token、Tool 参数或外部响应，因此需要显式错误分类和脱敏边界。

## 验收标准

- 定义稳定的 runtime 错误码，至少区分 timeout、cancel、budget、checkpoint、context、tool 和 model。
- Trace 保存错误码、失败步骤、重试次数和脱敏摘要，不保存原始密钥或完整敏感载荷。
- API 与 Trace 页面显示同一错误分类，并继续遵守当前 Token/Tool 参数脱敏规则。
- 增加单元测试覆盖敏感字段、嵌套异常和未知异常。
- 故障注入 suite 验证错误摘要足以定位失败类别。

## 非目标

- 不向终端用户暴露 Python stacktrace。
- 不在此 Issue 中引入第三方 APM。
