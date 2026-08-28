# CreatorOS Backend

FastAPI 模块化单体以 API、Worker、Scheduler 三类进程运行。当前纵向 MVP 已实现：

- 创作者画像、证据导入、Fixture/OpenAI 兼容 AI 工作流。
- 内容母版、四平台变体、版本与确定性风险检查。
- 动态能力注册表、微信公众号官方 API 连接器和人工降级。
- 发布审批、业务幂等、Transactional Outbox、未知结果核对。
- 指标导入、账号自身基线复盘和人工确认策略记忆。

## 本地运行

```bash
uv sync --project backend --all-groups
uv run --project backend alembic -c backend/alembic.ini upgrade head
uv run --project backend uvicorn creatoros.bootstrap.api:app --reload --app-dir backend/src
```

另一个终端启动 Worker：

```bash
uv run --project backend python -m creatoros.bootstrap.worker
```

默认使用 SQLite 和 Fixture 模型。公众号真实核验需要在环境中配置三个 `WECHAT_*` 变量；不要写入 `.env.example`、日志或测试 Fixture。

## 验证

```bash
uv run --project backend ruff check backend/src backend/tests
uv run --project backend pytest backend/tests
```
