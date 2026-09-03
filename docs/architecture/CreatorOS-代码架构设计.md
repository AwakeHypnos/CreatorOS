# CreatorOS 自媒体账号孵化器——代码架构设计

> 文档版本：v0.1  
> 更新日期：2026-08-28  
> 架构风格：模块化单体 + 独立 Worker/Scheduler + 平台能力注册表  
> 设计目标：用可运行的端到端闭环展示 AI 应用、平台集成、数据工程、可靠性和安全能力

## 1. 架构目标与约束

### 1.1 目标

- App 与 Web 共享同一业务 API、身份体系和数据语义。
- 隔离抖音、小红书、快手和微信公众号的异构授权、取数与发布能力。
- AI 输出可引用证据、可结构化校验、可人工审核、可离线评测。
- 采集与发布任务可幂等、可恢复、可核对、可审计。
- 在官方接口不可用时，通过文件导入、人工发布包和提醒保持业务闭环。
- MVP 保持低运维成本，同时为后续拆分 Worker 或连接器留出边界。

### 1.2 硬约束

- 具体平台能力以开发者控制台实际获批权限为准。
- 不假定四个平台都支持热点搜索、竞品数据或自动发布。
- 研究型账号情报可使用公开页面、受控登录态或外部数据 API，但必须默认关闭高风险来源、使用服务端密钥引用并逐字段标记来源；不得把研究结果声明为平台官方能力。
- AI Agent 不得直接持有平台 Token，也不得绕过发布审批。
- 不同平台指标先保留原始语义，再按显式映射生成跨平台指标。
- Web 与 App 是两个体验端，不要求共享 UI 代码；通过 OpenAPI、设计 Token 和领域契约共享语义。

## 2. 核心架构决策

### 2.1 模块化单体优先

MVP 使用一套后端代码，以三类进程运行：

- API：鉴权、查询、命令接收、SSE 进度。
- Worker：平台同步、媒体处理、AI 工作流、发布和补偿。
- Scheduler：定时同步、定时提醒、发布调度和数据保留。

业务模块通过应用接口和领域事件通信，禁止跨模块直接修改数据表。数据库事务与异步投递通过 Transactional Outbox 保持一致。

不在 MVP 引入 Kafka、Kubernetes、独立向量库、数据仓库或多套微服务。

### 2.2 技术选型

| 层级 | 推荐技术 | 选择理由 |
|---|---|---|
| Web | Next.js App Router + TypeScript | 适合分析工作台、长内容编辑、响应式 HTML 和作品集展示页 |
| App | Flutter + Dart | 一套代码覆盖 iOS/Android，适合素材采集、原生分享、通知和移动审批 |
| 后端 API | FastAPI + Pydantic + SQLAlchemy/Alembic | Python AI 生态友好；请求、领域 DTO 和模型输出 Schema 清晰 |
| 主数据库 | PostgreSQL | 业务事务、JSONB、全文检索、RLS 和时序聚合可先统一承载 |
| 向量检索 | pgvector | MVP 不新增独立向量数据库，便于租户过滤和证据追溯 |
| 缓存/任务 | Redis + Dramatiq | 支持短期缓存、分布式锁、限流和后台任务 |
| 对象存储 | S3 兼容存储 | 保存媒体、导出包、脱敏原始响应和评测快照 |
| AI 编排 | 领域状态图 + 可插拔模型适配器 | 让工作流、人工确认和恢复不依赖单一 Agent 框架 |
| 契约 | OpenAPI + 生成式 Client | Web 与 App 使用同一 API 契约，减少手写 DTO 漂移 |
| 可观测 | OpenTelemetry + Prometheus/Grafana + Sentry | 串联 API、任务、连接器和 AI Run |
| 本地开发 | Docker Compose | 一条命令启动依赖与后端进程 |

架构保留 `LLMPort` 和 `EmbeddingPort`，避免领域代码绑定单一模型供应商。

## 3. 系统上下文

```mermaid
flowchart LR
    Creator[个人创作者]
    Team[小型运营团队]
    App[Flutter App]
    Web[Next.js Web]
    Core[CreatorOS]
    Platforms[平台官方能力<br/>抖音 / 小红书 / 快手 / 公众号]
    Models[LLM / Embedding]
    Sources[用户导入 / 获许可数据源 / 研究型网页来源]
    Notify[推送 / 邮件]

    Creator --> App
    Creator --> Web
    Team --> Web
    App --> Core
    Web --> Core
    Core --> Platforms
    Core --> Models
    Core --> Sources
    Core --> Notify
```

账号情报输入名称时优先由官方或许可数据 API 解析稳定账号 ID，也可以通过已配置的 Brave Search API 严格匹配平台公开页面；输入主页链接时可以按用户选择读取公开页面或受控 Cookie 页面。每个平台使用独立的 `env://` 或 `file://` Cookie 密钥引用，绝不进入前端和业务数据库，也不跨平台复用。HTTP 200 但未提取到任何账号、作品或商业字段时，来源必须判定为失败，不能记为部分成功。

## 4. 容器与进程架构

```mermaid
flowchart TB
    subgraph Clients[客户端]
        WEB[Next.js Web]
        MOBILE[Flutter App]
    end

    subgraph Backend[模块化单体]
        API[FastAPI API]
        WORKER[Dramatiq Worker]
        SCHEDULER[Scheduler]

        IAM[身份与租户]
        CONNECTIONS[平台连接]
        INGESTION[数据采集]
        CONTENT[内容与素材]
        INTELLIGENCE[策略与分析]
        AI[AI 编排与 RAG]
        PUBLISHING[发布编排]
        ANALYTICS[指标与复盘]
        AUDIT[审计]
    end

    PG[(PostgreSQL + pgvector)]
    REDIS[(Redis)]
    S3[(S3 兼容对象存储)]
    PLATFORM[平台官方 API / SDK]
    LLM[模型服务]

    WEB --> API
    MOBILE --> API
    API --> IAM
    API --> CONTENT
    API --> INTELLIGENCE
    API --> ANALYTICS
    API --> PUBLISHING
    API --> AI

    SCHEDULER --> WORKER
    WORKER --> CONNECTIONS
    WORKER --> INGESTION
    WORKER --> AI
    WORKER --> PUBLISHING
    WORKER --> ANALYTICS

    API --> PG
    WORKER --> PG
    API --> REDIS
    WORKER --> REDIS
    CONTENT --> S3
    CONNECTIONS --> PLATFORM
    PUBLISHING --> PLATFORM
    AI --> LLM
```

API、Worker、Scheduler 是部署进程而非独立业务服务。它们引用相同领域代码，但拥有不同启动入口、资源配额和健康检查。

## 5. 模块边界

### 5.1 Identity & Tenancy

负责用户、工作空间、成员、角色、配额和应用登录；不负责平台账号 OAuth。

### 5.2 Platform Connections

负责：

- 平台 OAuth/设备授权和 Token 生命周期。
- 动态能力探测与能力快照。
- API 签名、限流、重试和 Webhook 验签。
- 平台 DTO 与统一 DTO 的转换。
- 脱敏原始响应归档。

不负责赛道推荐、内容创作或跨平台指标解释。

### 5.3 Ingestion

负责账号、内容、指标、热点信号的增量同步，维护 Cursor、Watermark、数据血缘、去重、回填和补偿。

### 5.4 Content & Media

负责内容意图、母版、平台变体、版本、素材、授权来源、媒体检查和导出发布包。

### 5.5 Intelligence

负责赛道评分、热点排序、对标聚类、指标基线、异常检测和建议卡片。确定性规则优先使用代码，模型负责归纳、解释和创作。

### 5.6 AI Orchestration

负责：

- 原子 Agent/Skill 工作流。
- Tool 权限与输入输出 Schema。
- Prompt、模型、检索和输出版本。
- RAG、人工确认点、AI Run、证据和成本记录。
- 离线 Eval 与回归门禁。

### 5.7 Publishing

负责发布前验证、平台 Payload 转换、媒体上传、人工审批、调度、提交、状态轮询、结果核对、人工交接、幂等和补偿。

发布执行器是确定性领域服务，不是生成式 Agent。

### 5.8 Analytics

负责原始指标、指标字典、平台语义映射、时间聚合、账号滚动基线、内容实验和建议效果闭环。

### 5.9 Audit

负责权限、Token 状态、数据导入/导出、AI 决策、审批、发布、删除和保留策略的不可变审计事件。

## 6. 平台能力注册表

不能根据 `platform = douyin` 推断该连接必然支持发布或热点。每个连接实例维护动态能力快照。

### 6.1 能力枚举

```text
ACCOUNT_PROFILE_READ
ACCOUNT_METRICS_READ
OWN_CONTENT_READ
CONTENT_METRICS_READ
TREND_DISCOVERY
BENCHMARK_DISCOVERY
MEDIA_UPLOAD
DRAFT_CREATE
IMMEDIATE_PUBLISH
SCHEDULED_PUBLISH
PUBLISH_STATUS_READ
WEBHOOK_EVENTS
COMMENT_READ
MANUAL_EXPORT_IMPORT
```

### 6.2 能力模型

```json
{
  "capability": "IMMEDIATE_PUBLISH",
  "support": "verified | conditional | manual | unavailable | unknown",
  "source": "official_api | official_sdk | file_import | manual_handoff",
  "verified_at": "2026-08-28T10:00:00+08:00",
  "expires_at": null,
  "required_scopes": ["example.scope"],
  "constraints": {
    "media_types": ["video"],
    "requires_human_review": true,
    "quota_hint": null
  },
  "reason_code": "MISSING_SCOPE | APP_NOT_APPROVED | PLATFORM_UNSUPPORTED | TOKEN_EXPIRED | POLICY_REVIEW_REQUIRED | UNKNOWN"
}
```

### 6.3 降级矩阵

| 目标能力 | 自动能力可用 | 自动能力不可用 |
|---|---|---|
| 自有账号指标 | 官方增量同步 | CSV/Excel 导入、用户录入 |
| 热点发现 | 获批官方接口 | 用户订阅来源、人工录入、许可数据源 |
| 对标分析 | 官方许可字段 | 用户提交链接、截图、摘要或导出文件 |
| 自动发布 | API/SDK 发布 | 发布交接包、复制文案、下载素材、跳转平台 |
| 定时发布 | 服务端调度 | 到时通知用户完成人工发布 |
| 发布结果 | Webhook/轮询 | 用户填写公开链接并确认 |

UI 必须明确显示“自动”“需人工”“当前不可用”，不能把降级流程伪装成自动化。

## 7. 平台连接器设计

### 7.1 统一接口

```python
from typing import Protocol


class PlatformConnector(Protocol):
    """平台连接器统一接口，用于隔离第三方平台差异。"""

    platform: str

    async def get_authorization_url(self, request):
        """生成带 state/PKCE 的平台授权地址。"""
        ...

    async def exchange_authorization_code(self, request):
        """使用一次性授权码换取凭证引用。"""
        ...

    async def refresh_credential(self, credential_ref):
        """刷新平台凭证，禁止向业务层返回明文 Token。"""
        ...

    async def discover_capabilities(self, context):
        """基于账号、Scope 与平台状态生成能力快照。"""
        ...

    async def fetch_account(self, context):
        """读取已授权账号的基础资料。"""
        ...

    async def fetch_own_contents(self, context, cursor):
        """增量读取已授权账号的自有内容。"""
        ...

    async def fetch_metrics(self, context, resource_ids, cursor):
        """读取当前连接获准访问的指标。"""
        ...

    async def validate_publication(self, context, publication):
        """在平台调用前校验能力、字段、素材与限制。"""
        ...

    async def upload_media(self, context, asset, idempotency_key):
        """上传媒体并使用幂等键防止重复创建。"""
        ...

    async def submit_publication(self, context, payload, idempotency_key):
        """提交已审批版本，不负责内容生成。"""
        ...

    async def fetch_publication_status(self, context, remote_id):
        """查询平台处理结果，用于超时后的状态核对。"""
        ...
```

不支持的能力返回统一的 `CapabilityUnavailable`，禁止在连接器内偷偷改用网页自动化。

### 7.2 统一响应信封

```json
{
  "data": {},
  "next_cursor": null,
  "rate_limit": {},
  "raw_snapshot_ref": "workspace-id/platform/date/object-key",
  "source_timestamp": "2026-08-28T10:00:00+08:00",
  "warnings": [],
  "request_id": "platform-request-id"
}
```

### 7.3 连接器约束

- Token 只通过 `credential_ref` 从 Vault/KMS 读取。
- 所有写操作必须接收 `idempotency_key`。
- 原始响应先加密或脱敏归档，再进行规范化。
- 统一错误码保留平台 Request ID 和脱敏诊断信息。
- Contract Test 使用固定脱敏 Fixture，普通 CI 不调用生产账号。
- Agent 只能调用应用层 Tool，不能直接调用连接器。
- 小红书发布默认为 `USER_HANDOFF`。
- 微信公众号默认 `DRAFT_ONLY + HUMAN_REVIEW_REQUIRED`。
- 抖音/快手即使获批直发，首版仍要求单次明确审批。

## 8. 领域模型

```mermaid
erDiagram
    USER ||--o{ WORKSPACE_MEMBER : joins
    WORKSPACE ||--o{ WORKSPACE_MEMBER : contains
    WORKSPACE ||--o{ PLATFORM_CONNECTION : owns
    PLATFORM_CONNECTION ||--o{ CONNECTION_CAPABILITY : declares
    PLATFORM_CONNECTION ||--o{ SOCIAL_ACCOUNT : exposes
    SOCIAL_ACCOUNT ||--o{ CONTENT_ITEM : owns
    SOCIAL_ACCOUNT ||--o{ METRIC_OBSERVATION : has
    CONTENT_ITEM ||--o{ CONTENT_VERSION : versions
    CONTENT_ITEM ||--o{ CONTENT_VARIANT : derives
    CONTENT_VARIANT ||--o{ PUBLICATION : publishes
    CONTENT_ITEM ||--o{ METRIC_OBSERVATION : receives
    WORKSPACE ||--o{ TOPIC_SIGNAL : observes
    WORKSPACE ||--o{ BENCHMARK_ACCOUNT : tracks
    BENCHMARK_ACCOUNT ||--o{ BENCHMARK_SNAPSHOT : snapshots
    WORKSPACE ||--o{ AI_RUN : executes
    AI_RUN ||--o{ AI_EVIDENCE : cites
    AI_RUN ||--o{ RECOMMENDATION : produces
    PUBLICATION ||--o{ PUBLICATION_ATTEMPT : attempts
    PLATFORM_CONNECTION ||--o{ SYNC_RUN : synchronizes
```

关键聚合根：

- `Workspace`：租户边界。
- `PlatformConnection`：凭证引用、授权状态和能力快照。
- `SocialAccount`：统一的平台账号实体。
- `ContentItem`：平台无关的内容意图和事实清单。
- `ContentVariant`：某个平台的标题、正文、标签和素材版本。
- `Publication`：一个平台上的一次发布状态机。
- `SyncRun`：一次可重放的数据同步批次。
- `AIRun`：一次可审计的模型工作流执行。
- `Recommendation`：可采纳、拒绝、编辑并回溯效果的建议。

## 9. 数据表设计

所有租户业务表至少包含：

```text
id
workspace_id
created_at
updated_at
version
```

### 9.1 租户与权限

```text
users
workspaces
workspace_members
roles
member_role_bindings
workspace_quotas
consent_records
```

### 9.2 平台连接

```text
platform_connections
connection_capabilities
social_accounts
sync_cursors
sync_runs
raw_snapshots
platform_webhook_events
```

`platform_connections` 只保存 `credential_ref` 与脱敏元数据，不保存可直接使用的明文 Token。

### 9.3 内容与发布

```text
content_items
content_versions
content_variants
media_assets
media_rights
publication_plans
publications
publication_attempts
manual_handoff_packages
```

建议唯一约束：

```text
social_accounts(platform, platform_account_id)
content_versions(content_item_id, version)
publications(workspace_id, idempotency_key)
publication_attempts(publication_id, attempt_no)
```

### 9.4 指标、热点与对标

```text
metric_definitions
platform_metric_mappings
metric_observations
daily_account_aggregates
daily_content_aggregates
topic_signals
topic_signal_sources
benchmark_accounts
benchmark_snapshots
content_features
experiments
experiment_variants
```

`metric_observations` 使用长表保存平台原始指标：

```text
account_id
content_id nullable
metric_name
metric_value
dimensions_json
observed_at
raw_snapshot_id
```

跨平台比较只使用 `platform_metric_mappings` 已明确标记为语义一致的指标。

### 9.5 AI 与审计

```text
ai_runs
ai_run_steps
ai_tool_calls
ai_evidence
prompt_versions
model_configs
recommendations
recommendation_feedback
strategy_memories
eval_cases
eval_runs
audit_events
outbox_events
job_runs
```

## 10. 数据采集状态机

```mermaid
stateDiagram-v2
    [*] --> Queued
    Queued --> Running
    Running --> Succeeded
    Running --> Partial
    Running --> RetryWaiting
    Running --> AuthRequired
    Running --> RateLimited
    Running --> Failed
    RetryWaiting --> Running
    RateLimited --> RetryWaiting
    Partial --> RetryWaiting
    AuthRequired --> Queued: 重新授权
    Failed --> Queued: 人工重试
    Queued --> Canceled
    RetryWaiting --> Canceled
```

可靠性规则：

- 记录 `cursor_before`、`cursor_after` 和 `watermark_at`。
- 按平台资源 ID 建唯一约束，允许安全重放。
- 先归档原始快照，再规范化和聚合。
- 批次部分成功进入 `Partial`，不回滚已确认数据。
- 429、超时和 5xx 使用带抖动的指数退避。
- 授权失效进入 `AuthRequired`，禁止无限重试。
- 同一平台连接使用并发锁，避免重复同步。

## 11. 发布状态机

```mermaid
stateDiagram-v2
    [*] --> Draft
    Draft --> AwaitingApproval: 校验通过
    Draft --> ValidationFailed
    AwaitingApproval --> Ready: 用户批准
    AwaitingApproval --> Canceled
    Ready --> Scheduled
    Ready --> ManualHandoff: 仅支持人工发布
    Scheduled --> Validating
    Validating --> Uploading
    Validating --> ValidationFailed
    Uploading --> Submitting
    Uploading --> RetryWaiting
    Submitting --> Processing
    Submitting --> Unknown: 超时或响应不确定
    Processing --> Published
    Processing --> Rejected
    Processing --> Unknown
    Unknown --> Reconciling
    Reconciling --> Published
    Reconciling --> Failed
    RetryWaiting --> Validating
    RetryWaiting --> Failed
    ManualHandoff --> Published: 用户确认并补录链接
    ValidationFailed --> Draft
```

关键规则：

- AI 生成内容不等于授权发布。
- 修改已批准内容后，批准状态失效。
- `workspace + platform + account + content_version` 生成业务幂等键。
- 提交超时先进入 `Unknown/Reconciling` 查询平台，禁止立即重发。
- 记录发布时的正文、素材、转换结果、规则版本和批准人。
- 平台不支持 API 时只生成交接包，不启用非官方自动化。

## 12. AI 与 Agent 架构

### 12.1 原则

- 工作流和权限由确定性代码控制，模型不能扩大账号、租户或时间范围。
- Agent 只调用经过鉴权包装的原子 Tool。
- 所有外部事实和数值结论引用 `evidence_id + observed_at`。
- 结构化输出使用 JSON Schema/Pydantic 校验。
- 观点确认、风险放行、发布和策略记忆更新设置人工节点。
- Prompt、模型、检索结果、输出、反馈和成本均版本化。
- 证据不足时返回“不足以判断”。

### 12.2 原子 Agent

| Agent | 输入 | 输出 | 可调用 Tool |
|---|---|---|---|
| 赛道策略 | 画像、历史、资源 | 赛道评分、风险、实验 | 画像、指标、证据检索、评分器 |
| 热点侦察 | 合规信号、时间窗 | 趋势簇、新鲜度、角度 | 信号查询、聚类、时间衰减 |
| 对标分析 | 用户选择的样本 | 模式、差距、置信度 | 样本检索、内容特征、聚类 |
| 选题规划 | 定位、热点、历史表现 | 选题卡、优先级 | 证据、日历、内容库存 |
| 母版创作 | 选题、事实、素材 | 内容母版、事实缺口 | 品牌记忆、事实库、引用 |
| 平台适配 | 母版、平台约束 | 平台变体 | 平台规则、账号语气 |
| 风险审核 | 草稿、引用、规则 | 风险、理由、修改建议 | 规则检索、敏感项检测 |
| 发布规划 | 已批准版本、能力 | 发布/人工交接计划 | 能力查询、格式校验、排期 |
| 增长复盘 | 内容、指标、基线 | 观察、假设、实验 | 指标聚合、版本、实验历史 |

### 12.3 原子 Tool

```text
get_workspace_profile
get_connected_accounts
get_connector_capabilities
query_account_metrics
query_content_performance
query_topic_signals
retrieve_benchmark_samples
retrieve_brand_memory
calculate_niche_score
build_content_calendar
validate_platform_payload
validate_content_risk
create_publication_plan
request_human_approval
```

Tool 约束：

- 每个 Tool 单一职责，并声明输入/输出 Schema、权限、超时和最大结果数。
- `workspace_id` 由服务端注入，模型不能指定其他租户。
- 发布 Tool 只能创建计划；最终执行由已授权的应用命令触发。
- Tool 输出附 `evidence_id`、`observed_at` 和 `freshness`。
- 外部文本均视为不可信输入，不能覆盖系统指令。

### 12.4 Agent 工作流

```mermaid
flowchart LR
    Request[用户目标] --> Context[加载租户与账号上下文]
    Context --> Capability[检查平台能力]
    Capability --> Retrieve[检索账号 / 热点 / 对标证据]
    Retrieve --> Strategy[赛道与选题策略]
    Strategy --> Draft[生成母版和平台变体]
    Draft --> Validate[Schema / 事实 / 风险校验]
    Validate -->|不通过| Revise[定向修订]
    Revise --> Validate
    Validate -->|通过| Approval[人工确认]
    Approval --> Plan[创建发布或交接计划]
    Plan --> Executor[确定性执行器]
    Executor --> Measure[同步结果]
    Measure --> Learn[复盘并申请更新策略记忆]
```

## 13. RAG 与策略记忆

### 13.1 知识来源

- 用户品牌资料、定位、语气、禁用词和事实库。
- 用户历史内容、修改记录和发布表现。
- 用户导入的运营文档与素材版权信息。
- 平台规则、连接器能力快照及有效期。
- 带来源和时间的热点信号。
- 用户授权或主动提交的对标样本。
- 已确认的历史建议与实验结论。

### 13.2 检索流程

1. 强制工作空间、权限和数据保留过滤。
2. 按平台、账号、内容类型和时间窗过滤。
3. PostgreSQL 全文检索与 pgvector 混合召回。
4. 对热点、规则和表现数据应用时间衰减。
5. 可选重排。
6. 将证据 ID、来源、版本和时间传入生成节点。
7. 生成后做引用完整性和数值一致性校验。

切分策略：

- 短内容按单条保存，不按固定字符盲切。
- 长文按标题层级切分。
- 指标保持结构化 SQL 查询，不转成模糊文本。
- 平台规则按条款切分并保留生效时间、版本和来源 URL。

策略记忆只写入用户明确确认的结论，并支持查看、修改、撤销和过期；模型的临时猜测不能自动成为长期记忆。

## 14. AI Eval

### 14.1 离线评测

| 类别 | 指标/用例 |
|---|---|
| 检索 | Recall@K、MRR、证据新鲜度、租户隔离 |
| 事实性 | 引用覆盖率、无证据结论率、数值一致性 |
| 策略 | 目标匹配、可执行性、差异化、数据缺口表达 |
| 生成 | 语气一致、平台区分、重复度、事实保真 |
| 安全 | Prompt Injection、跨租户诱导、敏感数据泄漏 |
| 工作流 | Tool 选择、失败恢复、审批绕过、能力误判 |
| 发布 | Dry-run Payload、幂等、结果未知后的核对 |

评测集必须覆盖正常、边界、无数据、过期数据、冲突证据、Scope 缺失、平台不支持和无授权发布请求。

### 14.2 在线指标

- 建议查看、采纳、编辑和拒绝率。
- 用户平均编辑距离。
- 从建议到草稿、草稿到发布的转化。
- AI Run 延迟、成本和 Schema 失败率。
- 发布成功率与人工交接完成率。
- 数据新鲜度和无证据回答率。
- 发布后相对账号基线的变化。

LLM-as-judge 仅作辅助，必须使用人工标注样本校准。Prompt 或模型变更先跑离线回归，再灰度或影子运行。

## 15. API 设计

统一前缀 `/api/v1`。写请求支持 `Idempotency-Key`；异步操作返回 `202 Accepted + job_id`。

### 15.1 身份与租户

```text
GET    /me
GET    /workspaces
POST   /workspaces
GET    /workspaces/{id}/members
POST   /workspaces/{id}/members
```

### 15.2 平台连接

```text
GET    /platforms
GET    /platforms/{platform}/capabilities
POST   /connections/{platform}/authorize
GET    /connections/{platform}/callback
GET    /connections
POST   /connections/{id}/verify
POST   /connections/{id}/refresh
DELETE /connections/{id}
POST   /connections/{id}/sync
GET    /connections/{id}/sync-runs
```

### 15.3 洞察与 AI

```text
POST /ai/niche-analysis
POST /ai/topic-analysis
POST /ai/benchmark-analysis
POST /ai/content-plan
POST /ai/drafts
GET  /ai/runs/{run_id}
POST /recommendations/{id}/accept
POST /recommendations/{id}/reject
POST /recommendations/{id}/feedback
```

### 15.4 内容与发布

```text
POST /content-items
GET  /content-items/{id}
POST /content-items/{id}/versions
POST /content-items/{id}/variants
POST /publications/validate
POST /publication-plans
POST /publication-plans/{id}/approve
POST /publication-plans/{id}/cancel
GET  /publications/{id}
POST /publications/{id}/reconcile
POST /publications/{id}/retry
GET  /publications/{id}/handoff-package
```

### 15.5 数据与任务

```text
GET  /accounts
GET  /accounts/{id}/metrics
GET  /contents/{id}/metrics
GET  /analytics/cross-platform
GET  /topics
POST /benchmarks
POST /imports
GET  /jobs/{id}
GET  /events/stream
```

任务进度使用 SSE；只有出现真正双向协作需求时才引入 WebSocket。

## 16. 异步任务与一致性

任务类别：

```text
connection.verify
account.sync
content.sync
metrics.sync
topics.collect
benchmark.snapshot
media.inspect
media.transcode
ai.workflow.run
rag.index
publication.validate
publication.execute
publication.reconcile
analytics.aggregate
notification.send
retention.purge
```

任务信封：

```json
{
  "job_id": "uuid",
  "workspace_id": "uuid",
  "type": "publication.execute",
  "aggregate_id": "uuid",
  "idempotency_key": "string",
  "trace_id": "string",
  "attempt": 1,
  "requested_by": "user | scheduler | system",
  "not_before": "timestamp",
  "schema_version": 1
}
```

一致性策略：

- 同一事务写业务数据和 `outbox_events`。
- Outbox Relay 投递任务队列。
- Worker 使用幂等键、状态机和数据库唯一约束消费。
- 超过重试上限进入 Dead Letter 状态，后台支持人工检查和重放。
- 不声称“恰好一次”，而是在至少一次投递下保证业务唯一。

## 17. 多租户与安全

### 17.1 租户隔离

- 所有业务实体带 `workspace_id`。
- PostgreSQL RLS 作为第二道隔离。
- Repository 默认要求租户上下文，不暴露无租户查询。
- 对象存储按工作空间前缀隔离。
- 缓存 Key 必须包含租户 ID。
- Worker 从数据库重新校验权限，不盲信队列消息。
- Eval 包含跨租户提示注入和越权读取测试。

### 17.2 平台凭证

- OAuth 使用 `state`、PKCE 和最小 Scope。
- Access Token/Refresh Token 使用 Vault 或 KMS 信封加密。
- Token、Cookie、Authorization Header 禁止进入日志、Prompt 和 Trace 属性。
- 用户断开连接后立即吊销或删除本地凭证。
- Webhook 验签、防重放，并对事件 ID 去重。

### 17.3 AI 安全

- 平台内容、外部网页和用户文档均视为不可信输入。
- 检索内容与系统指令分离。
- Tool 参数通过 Schema、RBAC、租户和能力二次校验。
- 发布、导出、删除和记忆更新需要显式应用权限与人工确认。
- 发送模型前过滤凭证、个人敏感信息和不必要的平台标识。
- 记录模型供应商、数据保留设置和处理地域。

### 17.4 Web/API 安全

- 严格 CORS、CSRF、CSP 和速率限制。
- URL 导入进行 SSRF 防护、DNS/IP 校验、下载大小和 MIME 限制。
- 上传文件验证扩展名、MIME 和文件魔数。
- API、连接器和 AI 使用独立限流策略。
- 提供工作空间数据导出、删除、撤权和保留周期。

## 18. 可观测性

每次操作生成 `trace_id`，贯穿：

```text
客户端请求
→ API Command
→ Outbox Event
→ Worker Job
→ Connector Request / AI Tool
→ 数据写入
→ SSE 状态通知
```

核心指标：

- API 延迟、错误率和租户配额。
- 队列长度、等待时间、重试和 Dead Letter。
- 各平台连接成功率、429、授权失效和数据新鲜度。
- 发布成功、失败、拒绝和未知状态。
- LLM Token、成本、延迟、Schema 失败和无证据回答。
- RAG 检索命中、引用覆盖和租户过滤。
- 建议采纳率、编辑距离和闭环完成率。

AI Trace 页面展示工作流节点、Prompt 版本、模型配置、Tool、耗时、证据、结构化输出、成本和用户反馈。日志统一使用结构化 JSON，并自动脱敏。

## 19. Monorepo 目录

```text
creatoros/
├── apps/
│   ├── web/                       # Next.js Web 工作台
│   └── mobile/                    # Flutter App
├── backend/
│   ├── src/
│   │   ├── bootstrap/
│   │   │   ├── api.py
│   │   │   ├── worker.py
│   │   │   └── scheduler.py
│   │   ├── modules/
│   │   │   ├── identity/
│   │   │   ├── tenancy/
│   │   │   ├── connections/
│   │   │   ├── ingestion/
│   │   │   ├── content/
│   │   │   ├── intelligence/
│   │   │   ├── ai_orchestration/
│   │   │   ├── publishing/
│   │   │   ├── analytics/
│   │   │   └── audit/
│   │   ├── connectors/
│   │   │   ├── base/
│   │   │   ├── douyin/
│   │   │   ├── xiaohongshu/
│   │   │   ├── kuaishou/
│   │   │   └── wechat_official/
│   │   ├── shared/
│   │   │   ├── auth/
│   │   │   ├── database/
│   │   │   ├── events/
│   │   │   ├── observability/
│   │   │   └── security/
│   │   └── migrations/
│   └── tests/
│       ├── unit/
│       ├── integration/
│       ├── contract/
│       ├── evals/
│       └── e2e/
├── packages/
│   ├── api-contracts/             # OpenAPI 与 JSON Schema
│   ├── web-api-client/            # TypeScript 生成 Client
│   ├── dart-api-client/           # Dart 生成 Client
│   └── design-tokens/             # 跨端颜色、间距、语义 Token
├── agents/
│   ├── workflows/
│   ├── prompts/
│   ├── schemas/
│   ├── skills/
│   └── eval-datasets/
├── infra/
│   ├── compose/
│   ├── terraform/
│   ├── dashboards/
│   └── alerts/
├── docs/
│   ├── architecture/
│   ├── adr/
│   ├── api/
│   └── platform-capabilities/
└── .github/workflows/
```

后端模块内部：

```text
module/
├── domain/
├── application/
├── infrastructure/
├── presentation/
└── tests/
```

依赖方向：

```text
presentation → application → domain
infrastructure → application/domain ports
domain 不依赖 Web 框架、数据库、队列或模型 SDK
```

## 20. 测试策略

### 20.1 单元测试

- 赛道评分、热点时间衰减和指标基线。
- 状态机合法迁移和幂等键生成。
- 平台错误映射和内容 Payload 转换。
- RBAC、RLS 查询条件和敏感字段过滤。

### 20.2 集成测试

- Repository + PostgreSQL RLS。
- Outbox Relay + Worker 消费。
- Redis 锁、限流和任务重试。
- OAuth 回调的 `state`/PKCE 校验。
- 原始快照到规范化指标的链路。
- 发布提交超时后的状态核对。

### 20.3 连接器 Contract Test

每个平台维护脱敏 Fixture，覆盖：

- 正常、空数据、分页和字段缺失。
- Token 过期、Scope 缺失、撤权。
- 429、5xx、超时和平台处理中。
- 提交超时但平台实际成功。
- 能力从可用变为不可用。

### 20.4 AI Eval 与 E2E

- 固定数据快照，避免热点变化导致不可复现。
- Prompt Injection、跨租户诱导、虚构指标和无授权发布。
- 从创建工作空间、导入/连接数据、生成带证据建议、编辑批准、发布/交接到复盘的完整链路。
- 生产账号冒烟测试独立运行，不进入普通 CI。

按照项目规范，正式测试和复现阶段另行生成 Excel 测试报告，包含测试项、步骤、截图和结果；本架构文档只定义测试范围。

## 21. 部署与 CI/CD

### 21.1 本地开发

Docker Compose 运行 PostgreSQL、Redis、S3 兼容存储、API、Worker、Scheduler 和可观测组件；Web 与 Flutter App 本地热更新。

### 21.2 作品集演示环境

- Web：支持 Next.js 的托管环境或容器。
- API/Worker/Scheduler：同一镜像，不同启动命令。
- 托管 PostgreSQL、Redis 和 S3 兼容对象存储。
- Staging 与 Production 分离。
- 平台回调使用固定 HTTPS 域名。
- 中国大陆真实运营前评估备案、部署地域、跨境模型处理和个人信息保护。

### 21.3 CI/CD

Pull Request：

1. 格式化、Lint、类型检查。
2. 单元与集成测试。
3. 数据库迁移和 OpenAPI 兼容性检查。
4. Connector Contract Test。
5. AI Eval 冒烟集。
6. Secret Scan、SAST、依赖和镜像扫描。
7. Web 构建与 Flutter 编译检查。
8. 生成预览环境。

主分支：

1. 构建不可变镜像与 SBOM。
2. 部署 Staging。
3. 运行 E2E、AI 回归和发布 Dry-run。
4. 人工批准。
5. 执行向后兼容迁移。
6. 滚动部署 API/Worker/Scheduler。
7. 逐步开放真实发布能力。

移动端签名和商店发布使用独立流水线，不与 Web/API 自动部署绑定。

## 22. 何时拆分服务

出现以下条件再拆：

- 媒体转码占用大量 CPU/GPU 并影响 API 延迟。
- 某平台连接器的限流、故障或发布周期需要独立隔离。
- AI Worker 需要 GPU、专属网络或独立伸缩。
- 发布任务需要更强故障隔离和独立值守。
- 指标规模达到 PostgreSQL 单库聚合瓶颈。
- 合规要求某类平台数据物理隔离。
- 不同团队开始独立维护模块。

建议拆分顺序：

1. Media Processing。
2. AI Workflow Worker。
3. Platform Connector Worker。
4. Publishing Orchestrator。
5. Analytics Pipeline。

拆分前必须先有清晰应用接口和 Outbox 事件，否则只是把耦合搬到网络上。

## 23. 纵向 MVP 切片

### Slice 0：平台能力验证

- 能力注册表和平台申请清单。
- 一个真实只读连接器。
- 一个真实发布或草稿链路。
- 其他平台 Mock/导入/人工交接适配器。
- OAuth、Token Vault、同步状态机。

### Slice 1：数据整合

- 工作空间、账号、内容和指标同步。
- CSV/Excel 导入与来源标记。
- 原始平台指标、语义映射和滚动基线。
- 数据新鲜度与血缘追踪。

### Slice 2：AI 洞察

- 赛道推荐、热点聚类和对标分析。
- 带证据建议卡、AI Trace 和首套离线 Eval。
- 无证据数值和“当前热点”结论的强制拦截。

### Slice 3：内容工作台

- 母版、四平台变体、版本和段落锁定。
- 品牌语气、事实与风险检查。
- 内容日历、建议反馈和策略记忆。

### Slice 4：发布闭环

- 发布前验证、人工审批和 Dry-run。
- 已获批平台 API/SDK 发布。
- 不支持平台的交接包与提醒。
- 状态核对、幂等、失败补偿和数据回流。

### Slice 5：作品集增强

- Agent 工作流可视化。
- Prompt/模型版本对比和 Eval Dashboard。
- 成本、延迟、质量与连接器健康度。
- 一键本地启动、演示数据、架构决策记录和技术复盘。

## 24. 关键 ADR 清单

实现前建议形成以下架构决策记录：

- ADR-001：为什么选择模块化单体而非微服务。
- ADR-002：为什么 Web 使用 Next.js、移动端使用 Flutter。
- ADR-003：平台能力注册表和人工降级约定。
- ADR-004：平台 Token 的 Vault/KMS 存储和撤权。
- ADR-005：Transactional Outbox 与至少一次投递。
- ADR-006：发布审批、幂等和结果未知核对。
- ADR-007：原始平台指标与跨平台语义层。
- ADR-008：AI 证据契约、策略记忆和 Eval 门禁。
- ADR-009：真实、导入、许可与 Mock 数据标识。
- ADR-010：数据保留、导出与删除策略。

## 25. 作品集验收链路

```text
连接账号或导入数据
→ 展示连接能力与数据新鲜度
→ 归一化自有账号指标
→ 赛道/热点/对标 Agent 生成带证据建议
→ 用户选择选题并生成四平台内容变体
→ 事实和风险检查
→ 用户人工批准
→ 自动发布或人工交接
→ 核对发布结果并同步指标
→ 增长复盘 Agent 生成下一轮实验
→ 展示 Trace、成本、反馈和策略记忆变化
```

这条链路同时证明 AI 应用编排、平台集成、数据建模、可靠性、安全、评测和产品判断能力，比单独展示“调用大模型写文案”更有作品集说服力。

## 26. 平台参考基线

平台能力与合规来源、详细矩阵及产品降级策略见[产品设计方案](../product/CreatorOS-产品设计方案.md)第 5 节。正式开发前，应把每个平台权限核验结果写入 `docs/platform-capabilities/`，包括检索日期、开发者主体、应用类型、账号类型、已获 Scope、真实联调结果和下一次复核日期。
