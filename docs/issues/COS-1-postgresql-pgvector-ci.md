# COS-1：在 CI 验证 PostgreSQL + pgvector 混合检索

| 字段 | 值 |
| --- | --- |
| 状态 | Open |
| 优先级 | High |
| 类型 | Production validation |
| 发现日期 | 2026-09-03 |
| 关联 Release | `v0.2.0-alpha.1` |

## 背景

混合检索已经实现 PostgreSQL FTS、pgvector 相似度、租户隔离、TTL 过滤和确定性融合，并提供可选真实数据库集成测试。本地生产证据运行时未配置 `CREATOROS_TEST_POSTGRES_URL`，因此该测试被跳过；SQLite 与 SQL 结构测试不能替代真实扩展和查询计划验证。

## 验收标准

- CI 启动与目标生产主版本一致的 PostgreSQL，并安装仓库声明的 pgvector 扩展版本。
- 执行 `backend/tests/integration/test_context_repository_postgres.py`，不得跳过。
- 验证 FTS、向量检索、融合排序、TTL、去重和跨租户隔离。
- 保存 `EXPLAIN (ANALYZE, BUFFERS)` 基线，确认 FTS 与向量索引实际命中。
- 将失败日志和环境版本保留为 CI artifact。

## 非目标

- 本 Issue 不负责容量压测或确定生产 SLO。
- 不以 SQLite、Mock 或纯 SQL 字符串断言作为关闭依据。
