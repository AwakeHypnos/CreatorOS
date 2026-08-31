/** 所有业务数据在 API 中允许声明的来源类型。 */
export type DataSourceType =
  | "official_api"
  | "user_import"
  | "licensed"
  | "public_web"
  | "authenticated_web"
  | "fixture";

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
  source_type: DataSourceType;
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

/** 账号情报查询可以按需启用的数据来源。 */
export type AccountLookupMethod =
  | "official_api"
  | "licensed_api"
  | "public_web"
  | "authenticated_web";

/** 作品卡片保留点赞数与置顶状态的原始语义。 */
export type AccountIntelligenceContent = {
  title: string;
  url: string;
  like_count: number | null;
  is_pinned: boolean;
  published_at: string | null;
};

/** 商品卡片只展示公开摘要，不包含订单或买家信息。 */
export type AccountIntelligenceProduct = {
  name: string;
  url: string | null;
  price: string | null;
  image_url: string | null;
};

/** 单字段来源用于在界面解释数值从哪里得到。 */
export type AccountFieldSource = {
  source_type: DataSourceType;
  source_id: string;
  observed_at: string;
};

/** 账号情报查询的持久化快照。 */
export type AccountIntelligenceSnapshot = {
  id: string;
  platform: string;
  query: string;
  status: "complete" | "partial" | "action_required" | "failed";
  account: {
    id: string | null;
    name: string | null;
    profile_url: string | null;
    avatar_url: string | null;
    description: string | null;
    follower_count: number | null;
    work_count: number | null;
  };
  pinned_content: AccountIntelligenceContent | null;
  top_liked_content: AccountIntelligenceContent | null;
  shop: Record<string, string | number> | null;
  products: AccountIntelligenceProduct[];
  field_sources: Record<string, AccountFieldSource>;
  sources: Array<AccountFieldSource & { warnings: string[] }>;
  missing_fields: string[];
  warnings: string[];
  observed_at: string;
  created_at: string;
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
export function sourceLabel(source: DataSourceType) {
  return {
    official_api: "真实官方接口",
    user_import: "用户导入",
    licensed: "许可数据",
    public_web: "公开页面",
    authenticated_web: "Cookie 登录态",
    fixture: "Fixture 演示",
  }[source];
}
