# CreatorOS Web

Next.js App Router + TypeScript 响应式工作台，覆盖画像、证据、创作、风险审核、平台能力、发布和复盘。

浏览器只访问同源 `/api/creatoros/*`；Next.js Route Handler 在服务端转发 FastAPI 请求并注入可选管理员令牌，令牌不会进入客户端 Bundle。

```bash
pnpm install
pnpm dev:web
```

默认访问 `http://localhost:3000`，服务端 API 地址由 `CREATOROS_API_BASE_URL` 配置。
