# CreatorOS Infrastructure

本地 Compose 提供 PostgreSQL/pgvector、Redis、MinIO、API、Worker、Scheduler 和 Web：

```bash
docker compose -f infra/compose/compose.yaml up --build
```

Staging 需要补充固定 HTTPS 域名、稳定出口 IP、外部密钥管理和备份策略。Compose 中的口令仅供本地开发，不能复制到 Staging。
