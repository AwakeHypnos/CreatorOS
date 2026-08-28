export type Capability = {
  capability: string;
  support: "verified" | "conditional" | "manual" | "unavailable" | "unknown";
  reason_code?: string | null;
  verified_at?: string;
};

export type Platform = {
  platform: string;
  source: "connection_snapshot" | "design_baseline";
  capabilities: Capability[];
};

export type BootstrapData = {
  workspace_id: string;
  profile: Profile | null;
  evidence_count: number;
  platforms: Platform[];
};

export type Profile = {
  id: string;
  goals: string;
  skills: string[];
  resources: string[];
  audience: string;
  weekly_hours: number;
  version: number;
};

export type Evidence = {
  id: string;
  title: string;
  content: string;
  source_type: "official_api" | "user_import" | "licensed" | "fixture";
  source_id: string;
  observed_at: string;
  confidence: "low" | "medium" | "high";
};

export type ContentVariant = {
  platform: string;
  title: string;
  body: string;
  tags: string[];
};

export type ContentItem = {
  id: string;
  topic: string;
  current_version: number;
  canonical_text: string;
  risk_status: "passed" | "blocked" | "pending";
  risk_items: Array<{ code: string; severity: string; message: string }>;
  approved_version: number | null;
  variants: ContentVariant[];
};

export type WorkflowResult = {
  run_id: string;
  content_item_id: string;
  niche_candidates: Array<{
    name: string;
    score: number;
    why: string;
    risk: string;
    experiment: string;
  }>;
  evidence_contract: {
    evidence_ids: string[];
    confidence: string;
    limitations: string[];
  };
};

export type PublicationPlan = {
  id: string;
  platform: string;
  mode: "official_draft" | "manual";
  state: string;
  approved_by: string | null;
  remote_id: string | null;
  error_message: string | null;
};

export type PerformanceReview = {
  observation: string;
  current_value: number;
  baseline_median: number | null;
  sample_size: number;
  hypothesis: string;
  evidence_limit: string;
  next_experiment: string;
  evidence_ids: string[];
};

export type StrategyMemory = {
  id: string;
  content: string;
  evidence_ids: string[];
  confirmed: boolean;
  revoked: boolean;
};

/** 将平台内部标识转换为用户可读名称。 */
export function platformLabel(platform: string) {
  return (
    {
      douyin: "抖音",
      xiaohongshu: "小红书",
      kuaishou: "快手",
      wechat_official: "微信公众号",
    }[platform] ?? platform
  );
}

/** 将数据来源转换为不可混淆的中文标签。 */
export function sourceLabel(source: Evidence["source_type"]) {
  return {
    official_api: "真实官方接口",
    user_import: "用户导入",
    licensed: "许可数据",
    fixture: "Fixture 演示",
  }[source];
}
