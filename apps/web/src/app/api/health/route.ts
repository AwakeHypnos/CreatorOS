/** 为容器和负载均衡器提供 Web 进程健康检查。 */
export async function GET() {
  return Response.json({ status: "ok" });
}
