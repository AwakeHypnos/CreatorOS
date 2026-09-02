import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiRequest } from "@/lib/api";
import { AgentRun, AgentTrace } from "@/lib/types";

import { TraceExplorer } from "./trace-explorer";

vi.mock("@/lib/api", () => ({ apiRequest: vi.fn() }));

const run: AgentRun = {
  run_id: "run-12345678",
  thread_id: "thread-1",
  workflow_name: "vertical-mvp",
  workflow_version: "1",
  status: "succeeded",
  next_step: null,
  step_index: 2,
  checkpoint_version: 2,
  budget: {
    max_steps: 32,
    max_tool_calls: 64,
    max_input_tokens: 100000,
    max_output_tokens: 20000,
  },
  usage: {
    steps: 2,
    tool_calls: 1,
    input_tokens: 120,
    output_tokens: 80,
    elapsed_ms: 42,
    cost_usd: 0.01,
  },
  cancel_requested_at: null,
  last_error: null,
  created_at: "2026-09-02T12:00:00+00:00",
  updated_at: "2026-09-02T12:00:01+00:00",
};

const trace: AgentTrace = {
  run: { ...run, input_data: {}, state_data: {}, output_data: { result: "ok" } },
  events: [
    {
      id: "event-1",
      sequence: 1,
      event_type: "checkpoint_saved",
      occurred_at: "2026-09-02T12:00:01+00:00",
      step_id: "finish",
      tool_call_id: null,
      artifact_id: null,
      payload: { checkpoint_version: 2 },
    },
  ],
  tool_calls: [],
  artifacts: [],
};

describe("TraceExplorer", () => {
  beforeEach(() => {
    vi.mocked(apiRequest).mockReset();
  });

  it("加载真实 Run 列表并展示 checkpoint 事件", async () => {
    vi.mocked(apiRequest).mockImplementation(async (path) => {
      if (path.startsWith("agent-runs?")) return [run];
      return trace;
    });

    render(<TraceExplorer />);

    expect(await screen.findByRole("heading", { name: "vertical-mvp" })).toBeInTheDocument();
    expect(screen.getByText("Checkpoint 已保存")).toBeInTheDocument();
    expect(screen.getByText(/checkpoint 2 · step 2/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "请求取消" })).toBeDisabled();
  });

  it("没有 Run 时展示诚实空状态", async () => {
    vi.mocked(apiRequest).mockResolvedValue([]);

    render(<TraceExplorer />);

    await waitFor(() => expect(screen.getByText("尚无 Agent Run")).toBeInTheDocument());
    expect(screen.getByText(/真实事件会出现在这里/)).toBeInTheDocument();
  });
});
