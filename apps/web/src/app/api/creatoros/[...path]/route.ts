import type { NextRequest } from "next/server";

type RouteContext = { params: Promise<{ path: string[] }> };

/** 只转发业务所需请求头，并在服务端注入演示管理员令牌。 */
async function proxyRequest(request: NextRequest, context: RouteContext) {
  const { path } = await context.params;
  const apiBase = process.env.CREATOROS_API_BASE_URL ?? "http://localhost:8000/api/v1";
  const target = new URL(`${apiBase}/${path.join("/")}`);
  target.search = request.nextUrl.search;

  const headers = new Headers();
  const contentType = request.headers.get("content-type");
  if (contentType) headers.set("content-type", contentType);
  headers.set("x-workspace-id", "demo-workspace");
  if (process.env.CREATOROS_DEMO_ADMIN_TOKEN) {
    headers.set("authorization", `Bearer ${process.env.CREATOROS_DEMO_ADMIN_TOKEN}`);
  }

  try {
    const upstream = await fetch(target, {
      method: request.method,
      headers,
      body: request.method === "GET" ? undefined : await request.arrayBuffer(),
      cache: "no-store",
    });
    return new Response(upstream.body, {
      status: upstream.status,
      headers: { "content-type": upstream.headers.get("content-type") ?? "application/json" },
    });
  } catch {
    return Response.json(
      { detail: "CreatorOS API 不可用，请确认后端已启动" },
      { status: 502 },
    );
  }
}

/** 代理 CreatorOS 只读请求。 */
export async function GET(request: NextRequest, context: RouteContext) {
  return proxyRequest(request, context);
}

/** 代理 CreatorOS 命令请求。 */
export async function POST(request: NextRequest, context: RouteContext) {
  return proxyRequest(request, context);
}
