"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";

import { apiRequest } from "@/lib/api";
import { AccountIntelligencePanel } from "./account-intelligence-panel";
import {
  BootstrapData,
  ContentItem,
  Evidence,
  PerformanceReview,
  platformLabel,
  PublicationPlan,
  sourceLabel,
  StrategyMemory,
  WorkflowResult,
} from "@/lib/types";

const initialProfile = {
  goals: "把真实工程过程转化为可信、可复用的 AI 应用内容",
  skills: "后端工程,AI 应用工程",
  resources: "CreatorOS 开发日志,架构决策记录",
  audience: "希望转型 AI 应用工程的开发者",
  weekly_hours: 8,
};

const initialEvidence = {
  title: "发布必须经过确定性应用服务",
  content: "Agent 只创建计划，发布、删除和策略记忆更新需要人工确认。",
  source_id: "docs/architecture/CreatorOS-代码架构设计.md",
  source_type: "user_import" as const,
  confidence: "high" as const,
};

/** 渲染并驱动 CreatorOS 第一条可解释内容闭环。 */
export function WorkspaceApp() {
  const [bootstrap, setBootstrap] = useState<BootstrapData | null>(null);
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [workflow, setWorkflow] = useState<WorkflowResult | null>(null);
  const [content, setContent] = useState<ContentItem | null>(null);
  const [plan, setPlan] = useState<PublicationPlan | null>(null);
  const [review, setReview] = useState<PerformanceReview | null>(null);
  const [memory, setMemory] = useState<StrategyMemory | null>(null);
  const [profileForm, setProfileForm] = useState(initialProfile);
  const [evidenceForm, setEvidenceForm] = useState(initialEvidence);
  const [draftText, setDraftText] = useState("");
  const [lockedSections, setLockedSections] = useState("");
  const [selectedPlatform, setSelectedPlatform] = useState("wechat_official");
  const [probeConfirmed, setProbeConfirmed] = useState(false);
  const [publicUrl, setPublicUrl] = useState("");
  const [message, setMessage] = useState("正在连接工作台…");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [accountLookupCompleted, setAccountLookupCompleted] = useState(false);

  /** 并行载入工作空间摘要和证据，避免首屏请求瀑布。 */
  const refresh = useCallback(async () => {
    try {
      const [summary, evidenceList] = await Promise.all([
        apiRequest<BootstrapData>("bootstrap"),
        apiRequest<Evidence[]>("evidence"),
      ]);
      setBootstrap(summary);
      setEvidence(evidenceList);
      setMessage("工作台已连接");
      setError(null);
    } catch (caught) {
      setMessage("API 未连接");
      setError(caught instanceof Error ? caught.message : "未知错误");
    }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => void refresh(), 0);
    return () => window.clearTimeout(timer);
  }, [refresh]);

  const completedSteps = useMemo(
    () => [
      accountLookupCompleted,
      Boolean(bootstrap?.profile),
      evidence.length > 0,
      Boolean(workflow),
      Boolean(content && content.risk_status === "passed"),
      Boolean(plan?.approved_by),
      Boolean(review),
    ],
    [
      accountLookupCompleted,
      bootstrap?.profile,
      content,
      evidence.length,
      plan?.approved_by,
      review,
      workflow,
    ],
  );

  /** 统一处理有副作用的用户动作并提供可见反馈。 */
  async function runAction(label: string, action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    setMessage(label);
    try {
      await action();
      setMessage(`${label} · 已完成`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "操作失败");
      setMessage(`${label} · 失败`);
    } finally {
      setBusy(false);
    }
  }

  /** 保存创作者画像，并刷新工作空间版本。 */
  function submitProfile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void runAction("保存创作者画像", async () => {
      await apiRequest("profiles", {
        method: "POST",
        body: JSON.stringify({
          ...profileForm,
          skills: profileForm.skills.split(",").map((item) => item.trim()).filter(Boolean),
          resources: profileForm.resources
            .split(",")
            .map((item) => item.trim())
            .filter(Boolean),
        }),
      });
      await refresh();
    });
  }

  /** 导入带来源、时间和可信度的证据。 */
  function submitEvidence(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void runAction("导入证据", async () => {
      await apiRequest("imports/evidence", {
        method: "POST",
        body: JSON.stringify({ ...evidenceForm, observed_at: new Date().toISOString() }),
      });
      await refresh();
    });
  }

  /** 运行 Fixture 或已配置的 OpenAI 兼容纵向工作流。 */
  function startWorkflow() {
    void runAction("生成赛道、选题与四平台内容", async () => {
      const result = await apiRequest<WorkflowResult>("ai/workflows/vertical-mvp", {
        method: "POST",
      });
      setWorkflow(result);
      const generatedContent = await apiRequest<ContentItem>(
        `content-items/${result.content_item_id}`,
      );
      setContent(generatedContent);
      setDraftText(generatedContent.canonical_text);
      setLockedSections("");
      setPlan(null);
      setReview(null);
      setMemory(null);
    });
  }

  /** 保存母版新版本，并在服务端重新执行风险检查和批准失效。 */
  function saveContentVersion() {
    if (!content) return;
    void runAction("保存内容新版本", async () => {
      const updated = await apiRequest<ContentItem>(`content-items/${content.id}/versions`, {
        method: "POST",
        body: JSON.stringify({
          canonical_text: draftText,
          locked_sections: lockedSections
            .split(",")
            .map((item) => item.trim())
            .filter(Boolean),
        }),
      });
      setContent(updated);
      setPlan(null);
    });
  }

  /** 创建发布计划；未验证平台会自动且明确地退化为人工交接。 */
  function createPlan() {
    if (!content) return;
    void runAction("创建发布计划", async () => {
      const result = await apiRequest<PublicationPlan>("publication-plans", {
        method: "POST",
        body: JSON.stringify({
          content_item_id: content.id,
          platform: selectedPlatform,
          account_id: "demo-account",
        }),
      });
      setPlan(result);
    });
  }

  /** 记录不可跳过的人工发布批准。 */
  function approvePlan() {
    if (!plan) return;
    void runAction("人工批准发布计划", async () => {
      setPlan(
        await apiRequest<PublicationPlan>(`publication-plans/${plan.id}/approve`, {
          method: "POST",
          body: JSON.stringify({ actor_id: "demo-reviewer" }),
        }),
      );
    });
  }

  /** 将外部副作用写入 Outbox，由 Worker 执行或生成人工交接。 */
  function executePlan() {
    if (!plan) return;
    void runAction("提交确定性发布执行器", async () => {
      setPlan(
        await apiRequest<PublicationPlan>(`publication-plans/${plan.id}/execute`, {
          method: "POST",
        }),
      );
    });
  }

  /** 从 API 刷新 Worker 已处理的发布状态。 */
  function refreshPlan() {
    if (!plan) return;
    void runAction("刷新发布状态", async () => {
      setPlan(await apiRequest<PublicationPlan>(`publication-plans/${plan.id}`));
    });
  }

  /** 保存人工发布公开链接，结束人工交接状态。 */
  function confirmManualResult() {
    if (!plan || !publicUrl) return;
    void runAction("回填人工发布结果", async () => {
      setPlan(
        await apiRequest<PublicationPlan>(`publication-plans/${plan.id}/manual-result`, {
          method: "POST",
          body: JSON.stringify({ public_url: publicUrl }),
        }),
      );
    });
  }

  /** 导入一条真实语义指标并生成相对账号自身基线的复盘。 */
  function buildReview() {
    if (!content) return;
    void runAction("导入结果并生成复盘", async () => {
      await apiRequest("imports/metrics", {
        method: "POST",
        body: JSON.stringify({
          account_id: "demo-account",
          content_id: content.id,
          platform: selectedPlatform,
          metric_name: "engagement_count",
          metric_value: 12,
          source_type: "user_import",
          source_id: `manual-result://${content.id}`,
          observed_at: new Date().toISOString(),
        }),
      });
      const result = await apiRequest<PerformanceReview>(
        `analytics/content/${content.id}/review`,
        {
          method: "POST",
          body: JSON.stringify({ metric_name: "engagement_count" }),
        },
      );
      setReview(result);
      setMemory(
        await apiRequest<StrategyMemory>("strategy-memories", {
          method: "POST",
          body: JSON.stringify({
            content: result.next_experiment,
            evidence_ids: result.evidence_ids,
          }),
        }),
      );
    });
  }

  /** 仅执行真实读取探测；创建测试草稿仍需独立显式确认。 */
  function verifyWechatReadOnly() {
    void runAction("核验公众号只读能力", async () => {
      await apiRequest("connections/wechat_official/verify", {
        method: "POST",
        body: JSON.stringify({ create_draft_probe: false, confirm_external_write: false }),
      });
      await refresh();
    });
  }

  /** 在用户显式确认后创建测试草稿并验证真实写能力。 */
  function verifyWechatDraft() {
    if (!probeConfirmed) return;
    void runAction("创建公众号测试草稿并核验", async () => {
      await apiRequest("connections/wechat_official/verify", {
        method: "POST",
        body: JSON.stringify({ create_draft_probe: true, confirm_external_write: true }),
      });
      setProbeConfirmed(false);
      await refresh();
    });
  }

  /** 只有用户确认后才让策略记忆生效。 */
  function confirmStrategyMemory() {
    if (!memory) return;
    void runAction("确认策略记忆", async () => {
      setMemory(
        await apiRequest<StrategyMemory>(`strategy-memories/${memory.id}/decision`, {
          method: "POST",
          body: JSON.stringify({ confirmed: true }),
        }),
      );
    });
  }

  return (
    <main>
      <header className="hero">
        <nav className="nav">
          <div className="brand"><span className="brand-mark">C</span>CreatorOS</div>
          <div className="nav-actions">
            <Link className="trace-link" href="/trace">AI Trace</Link>
            <div className={`connection ${error ? "is-error" : ""}`}>
              <span className="connection-dot" />{message}
            </div>
          </div>
        </nav>
        <div className="hero-grid">
          <section>
            <p className="eyebrow">有证据的内容闭环 · Vertical MVP</p>
            <h1>从一个真实判断，<br />走到下一轮实验。</h1>
            <p className="hero-copy">
              CreatorOS 不承诺爆款，也不伪装全平台自动化。每一步建议、审批和结果都能追溯。
            </p>
          </section>
          <aside className="progress-card">
            <p className="muted-label">本次闭环</p>
            <strong>{completedSteps.filter(Boolean).length} / {completedSteps.length}</strong>
            <div className="progress-track"><span style={{ width: `${completedSteps.filter(Boolean).length / completedSteps.length * 100}%` }} /></div>
            <p>{completedSteps.every(Boolean) ? "闭环已完成，可以沉淀策略。" : "继续完成下一个人工确认点。"}</p>
          </aside>
        </div>
      </header>

      {error && <div className="error-banner" role="alert"><strong>无法继续：</strong>{error}</div>}

      <section className="workspace-shell">
        <aside className="rail">
          {["账号", "画像", "证据", "创作", "审核", "发布", "复盘"].map((label, index) => (
            <div className={`rail-step ${completedSteps[index] ? "is-done" : ""}`} key={label}>
              <span>{completedSteps[index] ? "✓" : index + 1}</span>{label}
            </div>
          ))}
        </aside>

        <div className="workspace">
          <AccountIntelligencePanel onResolved={() => setAccountLookupCompleted(true)} />

          <section className="section-card" id="profile">
            <div className="section-heading">
              <div><p className="step-label">01 · 创作者画像</p><h2>先定义你能持续提供什么</h2></div>
              {bootstrap?.profile && <span className="pill verified">v{bootstrap.profile.version} 已保存</span>}
            </div>
            <form className="form-grid" onSubmit={submitProfile}>
              <label className="span-two">创作目标<textarea value={profileForm.goals} onChange={(event) => setProfileForm({ ...profileForm, goals: event.target.value })} /></label>
              <label>已有技能<input value={profileForm.skills} onChange={(event) => setProfileForm({ ...profileForm, skills: event.target.value })} /></label>
              <label>可用资源<input value={profileForm.resources} onChange={(event) => setProfileForm({ ...profileForm, resources: event.target.value })} /></label>
              <label>目标受众<input value={profileForm.audience} onChange={(event) => setProfileForm({ ...profileForm, audience: event.target.value })} /></label>
              <label>每周投入小时<input min="1" max="80" type="number" value={profileForm.weekly_hours} onChange={(event) => setProfileForm({ ...profileForm, weekly_hours: Number(event.target.value) })} /></label>
              <div className="form-actions span-two"><button className="button button-primary" disabled={busy} type="submit">保存画像</button></div>
            </form>
          </section>

          <section className="section-card" id="evidence">
            <div className="section-heading">
              <div><p className="step-label">02 · 证据输入</p><h2>每个事实都带着来源进入</h2></div>
              <span className="pill">{evidence.length} 条证据</span>
            </div>
            <form className="form-grid" onSubmit={submitEvidence}>
              <label>证据标题<input value={evidenceForm.title} onChange={(event) => setEvidenceForm({ ...evidenceForm, title: event.target.value })} /></label>
              <label>来源 ID<input value={evidenceForm.source_id} onChange={(event) => setEvidenceForm({ ...evidenceForm, source_id: event.target.value })} /></label>
              <label className="span-two">可观测事实<textarea value={evidenceForm.content} onChange={(event) => setEvidenceForm({ ...evidenceForm, content: event.target.value })} /></label>
              <div className="form-actions span-two"><button className="button button-secondary" disabled={busy} type="submit">导入为用户提供数据</button></div>
            </form>
            <div className="evidence-list">
              {evidence.slice(0, 4).map((item) => (
                <article className="evidence-row" key={item.id}>
                  <div><strong>{item.title}</strong><p>{item.content}</p></div>
                  <div className="evidence-meta"><span className={`source-tag source-${item.source_type}`}>{sourceLabel(item.source_type)}</span><time>{new Date(item.observed_at).toLocaleString("zh-CN")}</time></div>
                </article>
              ))}
            </div>
          </section>

          <section className="section-card" id="create">
            <div className="section-heading">
              <div><p className="step-label">03 · AI 洞察与创作</p><h2>一份母版，四种原生表达</h2></div>
              <button className="button button-primary" disabled={busy || !bootstrap?.profile || evidence.length === 0} onClick={startWorkflow} type="button">运行纵向工作流</button>
            </div>
            {!workflow && <div className="empty-state">保存画像并导入证据后，Fixture 模型会生成可重复验收的完整内容包。</div>}
            {workflow && (
              <div className="result-stack">
                <div className="niche-grid">
                  {workflow.niche_candidates.map((item, index) => (
                    <article className="niche-card" key={item.name}><span>0{index + 1}</span><h3>{item.name}</h3><strong>{item.score}</strong><p>{item.why}</p><small>验证：{item.experiment}</small></article>
                  ))}
                </div>
                <div className="contract-card"><span className="pill">置信度 {workflow.evidence_contract.confidence}</span><strong>引用 {workflow.evidence_contract.evidence_ids.length} 条证据</strong><p>{workflow.evidence_contract.limitations.join("；")}</p></div>
              </div>
            )}
            {content && (
              <div className="content-result">
                <div className="content-master"><p className="muted-label">内容母版 · v{content.current_version}</p><h3>{content.topic}</h3><p>{content.canonical_text}</p><span className={`pill ${content.risk_status === "passed" ? "verified" : "blocked"}`}>{content.risk_status === "passed" ? "风险检查通过" : "风险检查阻断"}</span></div>
                <div className="variant-grid">
                  {content.variants.map((variant) => (
                    <article className="variant-card" key={variant.platform}><span>{platformLabel(variant.platform)}</span><h4>{variant.title}</h4><p>{variant.body.replace(/<[^>]+>/g, " ").slice(0, 120)}…</p><small>{variant.tags.join(" · ")}</small></article>
                  ))}
                </div>
                <div className="editor-panel">
                  <label>编辑内容母版<textarea value={draftText} onChange={(event) => setDraftText(event.target.value)} /></label>
                  <label>锁定段落标识（逗号分隔）<input placeholder="核心观点,事实清单" value={lockedSections} onChange={(event) => setLockedSections(event.target.value)} /></label>
                  <div className="editor-actions"><span>保存后生成新版本，并使既有批准失效。</span><button className="button button-secondary" disabled={busy || draftText === content.canonical_text} onClick={saveContentVersion} type="button">保存新版本并重审</button></div>
                </div>
              </div>
            )}
          </section>

          <section className="section-card" id="capabilities">
            <div className="section-heading">
              <div><p className="step-label">04 · 平台能力与发布</p><h2>只启用真实验证过的自动能力</h2></div>
              <button className="button button-ghost" disabled={busy} onClick={verifyWechatReadOnly} type="button">核验公众号只读能力</button>
            </div>
            <div className="platform-grid">
              {bootstrap?.platforms.map((platform) => (
                <article className="platform-card" key={platform.platform}><div><h3>{platformLabel(platform.platform)}</h3><small>{platform.source === "connection_snapshot" ? "连接快照" : "设计基线"}</small></div><ul>{platform.capabilities.map((capability) => <li key={capability.capability}><span>{capability.capability}</span><span className={`pill ${capability.support}`}>{capability.support}</span></li>)}</ul></article>
              ))}
            </div>
            <div className="probe-panel">
              <label><input checked={probeConfirmed} onChange={(event) => setProbeConfirmed(event.target.checked)} type="checkbox" />我确认：此操作会在真实公众号草稿箱创建“CreatorOS 能力核验草稿”</label>
              <button className="button button-ghost" disabled={busy || !probeConfirmed} onClick={verifyWechatDraft} type="button">创建测试草稿并核验写能力</button>
            </div>
            <div className="publish-panel">
              <label>目标平台<select value={selectedPlatform} onChange={(event) => setSelectedPlatform(event.target.value)}>{["wechat_official", "douyin", "xiaohongshu", "kuaishou"].map((item) => <option key={item} value={item}>{platformLabel(item)}</option>)}</select></label>
              <button className="button button-secondary" disabled={busy || !content || content.risk_status !== "passed"} onClick={createPlan} type="button">创建发布计划</button>
              <button className="button button-secondary" disabled={busy || !plan || Boolean(plan.approved_by)} onClick={approvePlan} type="button">人工批准</button>
              <button className="button button-primary" disabled={busy || plan?.state !== "Ready"} onClick={executePlan} type="button">提交执行器</button>
            </div>
            {plan && <><div className="plan-status"><div><span className="muted-label">发布模式</span><strong>{plan.mode === "official_draft" ? "公众号官方草稿" : "人工发布交接"}</strong></div><div><span className="muted-label">当前状态</span><strong>{plan.state}</strong></div><div><span className="muted-label">批准人</span><strong>{plan.approved_by ?? "等待人工批准"}</strong></div></div><div className="plan-actions"><button className="button button-ghost" disabled={busy} onClick={refreshPlan} type="button">刷新 Worker 状态</button>{plan.state === "ManualHandoff" && <><input placeholder="https://平台公开内容链接" type="url" value={publicUrl} onChange={(event) => setPublicUrl(event.target.value)} /><button className="button button-secondary" disabled={busy || !publicUrl} onClick={confirmManualResult} type="button">确认人工发布结果</button></>}</div></>}
          </section>

          <section className="section-card" id="review">
            <div className="section-heading">
              <div><p className="step-label">05 · 结果与复盘</p><h2>把结果变成下一轮实验</h2></div>
              <button className="button button-primary" disabled={busy || !content} onClick={buildReview} type="button">导入示例结果并复盘</button>
            </div>
            {!review && <div className="empty-state">结果尚未回流。导入数据会明确标记为“用户导入”，不会伪装成平台接口。</div>}
            {review && <><div className="review-grid"><article><span>观察</span><p>{review.observation}</p></article><article><span>判断边界</span><p>{review.evidence_limit}</p></article><article><span>下一步实验</span><p>{review.next_experiment}</p></article></div>{memory && <div className="memory-panel"><div><span className="muted-label">策略记忆候选</span><strong>{memory.content}</strong><p>{memory.confirmed ? "已由用户确认并生效" : "尚未生效，模型不能自动写入长期记忆"}</p></div><button className="button button-primary" disabled={busy || memory.confirmed} onClick={confirmStrategyMemory} type="button">确认写入策略记忆</button></div>}</>}
          </section>
        </div>
      </section>
      <footer><span>CreatorOS · Vertical MVP v0.1</span><span>真实 · 导入 · 许可 · Fixture 始终显式区分</span></footer>
    </main>
  );
}
