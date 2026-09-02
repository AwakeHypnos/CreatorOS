"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";

import { apiRequest } from "@/lib/api";
import {
  AgentRun,
  AgentTrace,
  agentEventLabel,
  agentStatusLabel,
} from "@/lib/types";

/** 已终止 Run 不再接受取消请求。 */
const terminalStatuses = new Set(["succeeded", "failed", "canceled", "timed_out", "budget_exceeded"]);

/** 渲染 Run 选择、预算摘要、事件时间线、Tool 与 Artifact 证据。 */
export function TraceExplorer() {
  const [runs, setRuns] = useState<AgentRun[]>([]);
  const [selectedRunId, setSelectedRunId] = useState("");
  const [trace, setTrace] = useState<AgentTrace | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  /** 刷新当前工作空间的最近 Run，并保留仍然有效的选择。 */
  const loadRuns = useCallback(async () => {
    try {
      const nextRuns = await apiRequest<AgentRun[]>("agent-runs?limit=50");
      setRuns(nextRuns);
      if (nextRuns.length === 0) setTrace(null);
      setSelectedRunId((current) =>
        nextRuns.some((run) => run.run_id === current) ? current : (nextRuns[0]?.run_id ?? ""),
      );
      setError(null);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "无法读取 Agent Run");
    } finally {
      setLoading(false);
    }
  }, []);

  /** 读取选中 Run 的完整脱敏 Trace。 */
  const loadTrace = useCallback(async (runId: string) => {
    try {
      setTrace(await apiRequest<AgentTrace>(`agent-runs/${runId}/trace`));
      setError(null);
    } catch (caught) {
      setTrace(null);
      setError(caught instanceof Error ? caught.message : "无法读取 Agent Trace");
    }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => void loadRuns(), 0);
    return () => window.clearTimeout(timer);
  }, [loadRuns]);

  useEffect(() => {
    if (!selectedRunId) return;
    const timer = window.setTimeout(() => void loadTrace(selectedRunId), 0);
    return () => window.clearTimeout(timer);
  }, [loadTrace, selectedRunId]);

  const usageCards = useMemo(() => {
    if (!trace) return [];
    return [
      ["步骤", trace.run.usage.steps, trace.run.budget.max_steps],
      ["Tool", trace.run.usage.tool_calls, trace.run.budget.max_tool_calls],
      ["输入 Token", trace.run.usage.input_tokens, trace.run.budget.max_input_tokens],
      ["输出 Token", trace.run.usage.output_tokens, trace.run.budget.max_output_tokens],
    ] as const;
  }, [trace]);

  /** 请求取消当前 Run，并刷新服务端已持久化的取消时间。 */
  async function requestCancel() {
    if (!selectedRunId) return;
    try {
      await apiRequest(`agent-runs/${selectedRunId}/cancel`, { method: "POST" });
      await loadTrace(selectedRunId);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "无法取消 Agent Run");
    }
  }

  return (
    <main className="trace-page">
      <header className="trace-hero">
        <nav className="nav">
          <Link className="brand" href="/"><span className="brand-mark">C</span>CreatorOS</Link>
          <Link className="trace-link" href="/">返回工作台</Link>
        </nav>
        <div className="trace-hero-copy">
          <p className="eyebrow">Recoverable Agent Runtime</p>
          <h1>每一步，都有证据。</h1>
          <p>查看 checkpoint、重试、Tool、Artifact、预算与确定性终止原因。敏感字段在 API 层脱敏。</p>
        </div>
      </header>

      <section className="trace-shell">
        <div className="trace-toolbar">
          <label>
            Agent Run
            <select value={selectedRunId} onChange={(event) => setSelectedRunId(event.target.value)}>
              {runs.map((run) => (
                <option key={run.run_id} value={run.run_id}>
                  {run.workflow_name} · {run.run_id.slice(0, 8)} · {agentStatusLabel(run.status)}
                </option>
              ))}
            </select>
          </label>
          <button className="button button-secondary" onClick={() => void loadRuns()} type="button">刷新</button>
          <button
            className="button button-ghost"
            disabled={!trace || terminalStatuses.has(trace.run.status) || Boolean(trace.run.cancel_requested_at)}
            onClick={() => void requestCancel()}
            type="button"
          >
            请求取消
          </button>
        </div>

        {error && <div className="error-banner" role="alert">{error}</div>}
        {loading && <div className="trace-empty">正在读取 Runtime Trace…</div>}
        {!loading && runs.length === 0 && (
          <div className="trace-empty">
            <strong>尚无 Agent Run</strong>
            <p>当工作流接入可恢复 Runtime 后，真实事件会出现在这里。</p>
          </div>
        )}

        {trace && (
          <div className="trace-content">
            <section className="trace-summary">
              <div>
                <span className={`trace-status status-${trace.run.status}`}>{agentStatusLabel(trace.run.status)}</span>
                <h2>{trace.run.workflow_name}</h2>
                <p>v{trace.run.workflow_version} · checkpoint {trace.run.checkpoint_version} · step {trace.run.step_index}</p>
              </div>
              <div className="trace-run-meta">
                <span>Run ID<strong>{trace.run.run_id}</strong></span>
                <span>下一步<strong>{trace.run.next_step ?? "—"}</strong></span>
                <span>更新时间<strong>{new Date(trace.run.updated_at).toLocaleString("zh-CN")}</strong></span>
              </div>
            </section>

            <section className="usage-grid" aria-label="预算用量">
              {usageCards.map(([label, used, limit]) => (
                <article key={label}>
                  <span>{label}</span><strong>{used.toLocaleString()}</strong><small>/ {limit.toLocaleString()}</small>
                  <div><i style={{ width: `${Math.min(100, used / Math.max(1, limit) * 100)}%` }} /></div>
                </article>
              ))}
            </section>

            <div className="trace-columns">
              <section className="trace-panel">
                <div className="trace-panel-heading"><span>事件时间线</span><strong>{trace.events.length}</strong></div>
                <ol className="event-timeline">
                  {trace.events.map((event) => (
                    <li key={event.id}>
                      <span className={`event-dot event-${event.event_type}`} />
                      <div><strong>{agentEventLabel(event.event_type)}</strong><small>#{event.sequence} · {event.step_id ?? "run"}</small></div>
                      <time>{new Date(event.occurred_at).toLocaleTimeString("zh-CN")}</time>
                      {Object.keys(event.payload).length > 0 && <pre>{JSON.stringify(event.payload, null, 2)}</pre>}
                    </li>
                  ))}
                </ol>
              </section>

              <aside className="trace-side">
                <section className="trace-panel">
                  <div className="trace-panel-heading"><span>Tool 调用</span><strong>{trace.tool_calls.length}</strong></div>
                  {trace.tool_calls.length === 0 && <p className="trace-muted">当前 Run 没有 Tool 调用。</p>}
                  {trace.tool_calls.map((tool) => (
                    <article className="tool-row" key={tool.id}>
                      <div><strong>{tool.tool_name}</strong><span className={`trace-status status-${tool.status}`}>{tool.status}</span></div>
                      <small>{tool.step_id} · attempt {tool.attempt} · timeout {tool.timeout_seconds}s</small>
                    </article>
                  ))}
                </section>
                <section className="trace-panel">
                  <div className="trace-panel-heading"><span>Artifacts</span><strong>{trace.artifacts.length}</strong></div>
                  {trace.artifacts.length === 0 && <p className="trace-muted">当前 Run 没有 Artifact。</p>}
                  {trace.artifacts.map((artifact) => (
                    <article className="artifact-row" key={artifact.id}>
                      <span>{artifact.kind}</span><strong>{artifact.name}</strong><small>{artifact.media_type} · {artifact.size_bytes} B</small>
                    </article>
                  ))}
                </section>
                <details className="trace-panel state-inspector">
                  <summary>Checkpoint 状态</summary>
                  <pre>{JSON.stringify({ input: trace.run.input_data, state: trace.run.state_data, output: trace.run.output_data }, null, 2)}</pre>
                </details>
              </aside>
            </div>
          </div>
        )}
      </section>
    </main>
  );
}
