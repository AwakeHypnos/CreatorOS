import { describe, expect, it } from "vitest";

import { agentEventLabel, agentStatusLabel, platformLabel, sourceLabel } from "./types";

describe("运行时来源标签", () => {
  it("不会把 Fixture 显示成真实接口", () => {
    expect(sourceLabel("fixture")).toBe("Fixture 演示");
    expect(sourceLabel("official_api")).toBe("真实官方接口");
  });

  it("为四个平台提供用户可读名称", () => {
    expect(platformLabel("wechat_official")).toBe("微信公众号");
    expect(platformLabel("xiaohongshu")).toBe("小红书");
  });

  it("为 Runtime 状态和事件提供可读标签", () => {
    expect(agentStatusLabel("budget_exceeded")).toBe("预算耗尽");
    expect(agentEventLabel("checkpoint_saved")).toBe("Checkpoint 已保存");
  });
});
