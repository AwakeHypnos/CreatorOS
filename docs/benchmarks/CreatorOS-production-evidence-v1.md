# CreatorOS Production Evidence Benchmark v1

## 目的

本基准用于固定 CreatorOS Agent runtime 第一版生产证据，覆盖可恢复执行、上下文检索和受控子 Agent 委托的关键失败路径。原始结果保存在 [`results/2026-09-03-production-evidence-v1.json`](results/2026-09-03-production-evidence-v1.json)。

## 运行快照

| 项目 | 值 |
| --- | --- |
| 基准版本 | `creatoros-production-evidence-v1` |
| 观测时间 | `2026-09-03T01:52:38.688228+08:00` |
| Git commit | `3bdab5aad03cb1d9bc2b3343ea8d1659edf2e9d2` |
| 工作区状态 | clean |
| Python | `3.14.5` |
| 平台 | `Windows-11-10.0.26200-SP0` |
| 重复轮数 | 5 |
| 总体结果 | 3 个套件、15 次套件运行全部通过，共执行 65 个测试 |

## 结果

下表耗时是从独立启动 pytest 进程到进程退出的墙钟时间，包含解释器和测试框架启动成本，不等同于单个业务调用延迟。

| 套件 | 每轮测试数 | 通过轮数 | 通过率 | 最小值（秒） | 中位数（秒） | P95（秒） | 最大值（秒） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 生产故障注入 | 5 | 5/5 | 100% | 2.180 | 2.205 | 2.258 | 2.258 |
| 混合检索评测 | 6 | 5/5 | 100% | 2.031 | 2.177 | 2.263 | 2.278 |
| 三段子 Agent 委托管线 | 2 | 5/5 | 100% | 2.246 | 2.267 | 2.452 | 2.482 |

## 覆盖范围

- 模型连续超时：验证有限重试后进入 `timed_out`，且不产生内容副作用。
- Tool 重复调用：验证幂等键冲突时事务回滚，不写入错误 checkpoint。
- Worker 提交后崩溃：验证任务重放不会重复提取策略记忆候选。
- 脏检索结果：验证重复项和过期项被过滤，跨租户结果被拒绝。
- 检索质量：验证 Recall@K、MRR、新鲜度、来源覆盖、无结果准确率和租户隔离。
- 受控委托：验证研究、创作、审核使用独立任务和引用式输入完成串联，不共享整段上下文。

## 复现

在 `backend` 目录运行：

```powershell
uv run python scripts/run_production_benchmark.py `
  --iterations 5 `
  --output ../docs/benchmarks/results/2026-09-03-production-evidence-v1.json
```

runner 以非零退出码报告任一套件失败，并在 JSON 中保留每轮退出码、测试摘要和墙钟耗时。

## 已知边界

- 本次环境未提供 `CREATOROS_TEST_POSTGRES_URL`，真实 PostgreSQL + pgvector 集成测试未执行；仓库内 SQL 和可选集成测试仍保留，不能据此宣称真实数据库路径已通过验证。
- 故障注入和委托管线使用本地 SQLite 与确定性测试执行器，不代表外部模型或平台 API 的容量、延迟与可靠性。
- benchmark 是正确性与可重放证据，不是高并发压测，也不设定生产 SLO。
- 当前纵向 Agent 默认使用冻结输入回退检索器；生产部署必须注入 PostgreSQL 混合检索实现。
