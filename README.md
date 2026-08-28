# CreatorOS

CreatorOS 是面向个人创作者和小型内容团队的 AI 跨平台内容运营工作台，覆盖创作者定位、赛道评估、热点与对标分析、多平台内容适配、发布编排和结果复盘。

项目目标不是实现无授权的“全平台自动化”，而是完成一条可解释、可审核、可恢复、可评测的内容运营闭环，并作为 AI 应用工程师作品集展示。

## 当前状态

首个 Web 纵向 MVP 已进入可运行状态，默认使用 Fixture 模型和人工平台降级：

```text
创作者画像 → 证据导入 → 赛道/选题 → 一题四稿 → 风险审核
→ 人工批准 → 公众号草稿或人工交接 → 指标导入 → 可解释复盘
```

- [产品设计方案](docs/product/CreatorOS-产品设计方案.md)
- [代码架构设计](docs/architecture/CreatorOS-代码架构设计.md)
- [平台能力核验](docs/platform-capabilities/README.md)
- [架构决策记录](docs/adr/README.md)

## 计划中的工程结构

```text
CreatorOS/
├── apps/
│   ├── web/                 # Next.js Web 工作台
│   └── mobile/              # Flutter App
├── backend/                 # FastAPI 模块化单体及 Worker
├── agents/                  # Agent、Skill、Prompt、Schema 和 Eval
├── infra/                   # 本地编排、部署、监控与告警
└── docs/
    ├── product/
    ├── architecture/
    ├── adr/
    └── platform-capabilities/
```

## 快速开始

```bash
cp .env.example .env
make install
make dev-api
```

另开终端运行 `make dev-web`。完整依赖和 Worker 使用 `make compose-up`。

当前环境未配置公众号真实凭证，因此公众号读取和草稿能力仍为 `conditional`；任何自动取数或草稿能力必须先记录官方来源、权限条件和真实联调结果。
