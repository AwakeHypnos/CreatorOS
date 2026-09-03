"use client";

import { FormEvent, useState } from "react";

import { apiRequest } from "@/lib/api";
import {
  AccountIntelligenceContent,
  AccountIntelligenceSnapshot,
  AccountLookupMethod,
  platformLabel,
  sourceLabel,
} from "@/lib/types";

/** 父级工作流只需要知道是否取得过真实账号数据。 */
type AccountIntelligencePanelProps = {
  onResolved: () => void;
};

/** 可由用户逐项启用的数据来源及其风险提示。 */
const methodOptions: Array<{ value: AccountLookupMethod; label: string }> = [
  { value: "official_api", label: "官方 API" },
  { value: "licensed_api", label: "许可 API" },
  { value: "public_web", label: "公开页面" },
  { value: "authenticated_web", label: "Cookie 登录态" },
];

/** 后端缺失字段到中文界面的稳定映射。 */
const missingFieldLabels: Record<string, string> = {
  description: "简介",
  follower_count: "粉丝数",
  work_count: "作品数",
  pinned_content: "置顶作品",
  top_liked_content: "最高赞作品",
  shop: "店铺",
  products: "商品",
};

/** 提供账号名称或主页链接查询，并展示逐字段来源。 */
export function AccountIntelligencePanel({ onResolved }: AccountIntelligencePanelProps) {
  const [platform, setPlatform] = useState("douyin");
  const [query, setQuery] = useState("");
  const [methods, setMethods] = useState<AccountLookupMethod[]>(
    methodOptions.map((item) => item.value),
  );
  const [result, setResult] = useState<AccountIntelligenceSnapshot | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  /** 允许用户关闭高风险来源，同时保证来源列表不重复。 */
  function toggleMethod(method: AccountLookupMethod) {
    setMethods((current) =>
      current.includes(method)
        ? current.filter((item) => item !== method)
        : [...current, method],
    );
  }

  /** 创建一次持久化查询快照，名称可由数据或搜索 API 解析，链接可直接采集。 */
  async function submitLookup(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const snapshot = await apiRequest<AccountIntelligenceSnapshot>(
        "account-intelligence/lookups",
        {
          method: "POST",
          body: JSON.stringify({ platform, query, methods }),
        },
      );
      setResult(snapshot);
      if (snapshot.status === "complete" || snapshot.status === "partial") {
        onResolved();
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "账号查询失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="section-card account-intelligence" id="account-intelligence">
      <div className="section-heading">
        <div>
          <p className="step-label">00 · 账号情报</p>
          <h2>输入名称或主页链接，读取可证明的数据</h2>
        </div>
        {result && <span className={`pill lookup-${result.status}`}>{statusLabel(result.status)}</span>}
      </div>

      <form className="account-query-form" onSubmit={submitLookup}>
        <label>
          平台
          <select value={platform} onChange={(event) => setPlatform(event.target.value)}>
            {['douyin', 'xiaohongshu', 'wechat_official'].map((item) => (
              <option key={item} value={item}>{platformLabel(item)}</option>
            ))}
          </select>
        </label>
        <label className="account-query-input">
          账号名称或主页链接
          <input
            onChange={(event) => setQuery(event.target.value)}
            placeholder="输入账号名称，或粘贴 https:// 主页链接"
            required
            value={query}
          />
        </label>
        <button className="button button-primary" disabled={busy || !query.trim() || methods.length === 0} type="submit">
          {busy ? "查询中…" : "立即查询"}
        </button>
      </form>

      <div className="method-picker" aria-label="数据来源">
        {methodOptions.map((item) => (
          <label key={item.value}>
            <input
              checked={methods.includes(item.value)}
              onChange={() => toggleMethod(item.value)}
              type="checkbox"
            />
            {item.label}
          </label>
        ))}
      </div>
      <p className="account-query-note">
        名称查询可使用官方/许可数据 API，或通过 Brave Search API 定位平台公开页面。Cookie 从服务端密钥引用读取，不会进入浏览器。
      </p>

      {error && <div className="inline-error" role="alert">{error}</div>}
      {result && <AccountIntelligenceResult result={result} />}
    </section>
  );
}

/** 把持久化快照分成资料、作品、店铺和来源四组展示。 */
function AccountIntelligenceResult({ result }: { result: AccountIntelligenceSnapshot }) {
  return (
    <div className="account-result">
      <div className="account-profile-card">
        <div>
          <p className="muted-label">{platformLabel(result.platform)}账号</p>
          <h3>{result.account.name ?? "尚未解析账号"}</h3>
          <p>{result.account.description ?? "当前来源没有返回账号简介。"}</p>
          {result.account.profile_url && (
            <a href={result.account.profile_url} rel="noreferrer" target="_blank">打开账号主页 ↗</a>
          )}
        </div>
        <div className="account-metrics">
          <MetricCard label="粉丝数" value={formatCount(result.account.follower_count)} />
          <MetricCard label="作品数" value={formatCount(result.account.work_count)} />
        </div>
      </div>

      <div className="account-content-grid">
        <ContentCard content={result.pinned_content} empty="未取得置顶作品" label="置顶作品" />
        <ContentCard content={result.top_liked_content} empty="未取得可比较的点赞数据" label="最高赞作品" />
      </div>

      <div className="commerce-card">
        <div>
          <p className="muted-label">店铺与商品</p>
          <h3>{String(result.shop?.name ?? "未取得店铺信息")}</h3>
          {result.shop?.url && (
            <a href={String(result.shop.url)} rel="noreferrer" target="_blank">打开店铺 ↗</a>
          )}
        </div>
        <div className="product-list">
          {result.products.length === 0 && <span>当前来源没有返回商品。</span>}
          {result.products.map((product) => (
            <article key={product.url ?? product.name}>
              <strong>{product.name}</strong>
              <span>{product.price ?? "价格未提供"}</span>
              {product.url && <a href={product.url} rel="noreferrer" target="_blank">商品链接 ↗</a>}
            </article>
          ))}
        </div>
      </div>

      <div className="lookup-evidence">
        <div>
          <p className="muted-label">实际数据来源</p>
          <div className="source-list">
            {result.sources.length === 0 && <span>本次没有可执行的数据来源。</span>}
            {result.sources.map((source) => (
              <span className={`source-tag source-${source.source_type}`} key={`${source.source_type}-${source.source_id}`}>
                {sourceLabel(source.source_type)} · {new Date(source.observed_at).toLocaleString("zh-CN")}
              </span>
            ))}
          </div>
        </div>
        {result.missing_fields.length > 0 && (
          <p>缺失字段：{result.missing_fields.map((item) => missingFieldLabels[item] ?? item).join("、")}</p>
        )}
        {result.warnings.map((warning) => <p key={warning}>{warning}</p>)}
      </div>
    </div>
  );
}

/** 渲染单一指标并保留未知值与真实零值的区别。 */
function MetricCard({ label, value }: { label: string; value: string }) {
  return <article><span>{label}</span><strong>{value}</strong></article>;
}

/** 渲染置顶或最高赞作品卡片。 */
function ContentCard({
  content,
  empty,
  label,
}: {
  content: AccountIntelligenceContent | null;
  empty: string;
  label: string;
}) {
  return (
    <article>
      <span>{label}</span>
      <h3>{content?.title ?? empty}</h3>
      {content?.like_count !== null && content?.like_count !== undefined && (
        <p>{formatCount(content.like_count)} 赞</p>
      )}
      {content && <a href={content.url} rel="noreferrer" target="_blank">查看作品 ↗</a>}
    </article>
  );
}

/** 使用中文单位展示较大计数，同时不把未知值伪装成零。 */
function formatCount(value: number | null) {
  if (value === null) return "未取得";
  return new Intl.NumberFormat("zh-CN", { notation: "compact", maximumFractionDigits: 1 }).format(value);
}

/** 将快照状态转换为可执行的中文提示。 */
function statusLabel(status: AccountIntelligenceSnapshot["status"]) {
  return {
    complete: "字段完整",
    partial: "部分字段",
    action_required: "需要配置",
    failed: "查询失败",
  }[status];
}
