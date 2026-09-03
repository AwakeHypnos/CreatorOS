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

/** Agent Run 已消耗的确定性预算计数。 */
export type AgentUsage = {
  steps: number;
  tool_calls: number;
  input_tokens: number;
  output_tokens: number;
  elapsed_ms: number;
  cost_usd: number;
};

/** Trace 列表与详情共用的 Agent Run 当前状态。 */
export type AgentRun = {
  run_id: string;
  thread_id: string;
  workflow_name: string;
  workflow_version: string;
  status: string;
  next_step: string | null;
  step_index: number;
  checkpoint_version: number;
  budget: Record<string, number>;
  usage: AgentUsage;
  cancel_requested_at: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
  input_data?: Record<string, unknown>;
  state_data?: Record<string, unknown>;
  output_data?: Record<string, unknown>;
};

/** 按 Run 内序号排序的不可变 Runtime 事件。 */
export type AgentEvent = {
  id: string;
  sequence: number;
  event_type: string;
  occurred_at: string;
  step_id: string | null;
  tool_call_id: string | null;
  artifact_id: string | null;
  payload: Record<string, unknown>;
};

/** Trace 页面展示的脱敏 Tool 调用事实。 */
export type AgentToolCall = {
  id: string;
  step_id: string;
  tool_name: string;
  status: string;
  attempt: number;
  timeout_seconds: number;
  arguments: Record<string, unknown>;
  result: Record<string, unknown> | null;
  error_code: string | null;
  error_message: string | null;
  requested_at: string;
  started_at: string | null;
  completed_at: string | null;
};

/** Trace 页面展示的 Artifact 引用与完整性元数据。 */
export type AgentArtifact = {
  id: string;
  step_id: string;
  kind: string;
  name: string;
  locator: string;
  media_type: string;
  size_bytes: number;
  sha256: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
};

/** 聚合单个 Run 的 checkpoint、事件、Tool 和 Artifact。 */
export type AgentTrace = {
  run: AgentRun;
  events: AgentEvent[];
  tool_calls: AgentToolCall[];
  artifacts: AgentArtifact[];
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

/** 将 Agent Run 状态转换为 Trace 页面使用的中文标签。 */
export function agentStatusLabel(status: string) {
  return (
    {
      created: "已创建",
      running: "运行中",
      waiting: "等待中",
      succeeded: "已完成",
      failed: "失败",
      canceled: "已取消",
      timed_out: "已超时",
      budget_exceeded: "预算耗尽",
    }[status] ?? status
  );
}

/** 将 Runtime 事件类型转换为紧凑的中文说明。 */
export function agentEventLabel(eventType: string) {
  return (
    {
      run_created: "Run 已创建",
      run_started: "Run 已启动",
      step_started: "步骤开始",
      step_completed: "步骤完成",
      step_failed: "步骤失败",
      retry_scheduled: "安排重试",
      tool_call_requested: "Tool 已请求",
      tool_call_completed: "Tool 已完成",
      artifact_created: "产物已创建",
      checkpoint_saved: "Checkpoint 已保存",
      run_succeeded: "Run 已完成",
      run_failed: "Run 失败",
      run_canceled: "Run 已取消",
      run_timed_out: "Run 已超时",
      budget_exceeded: "预算耗尽",
    }[eventType] ?? eventType
  );
}
