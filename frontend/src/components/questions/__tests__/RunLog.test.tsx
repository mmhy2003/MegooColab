import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { QuestionView } from "@/components/questions/QuestionView";
import { RunLog } from "@/components/questions/RunLog";
import type { Question } from "@/lib/questions";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => "/questions",
  useSearchParams: () => new URLSearchParams(),
}));

const nobody = { user: null, agent: null };
const Q: Question = {
  id: "q1",
  ref: "SW-Q55",
  target: { id: "p1", key: "SW", name: "SalsaWeb" },
  title: "How is the token refreshed?",
  body: "How is the token refreshed?",
  context: "",
  status: "needs_human",
  answer_md: null,
  citations: [],
  answer_source: null,
  answered_by: nobody,
  answering: null,
  draft: null,
  reject_reason: null,
  redacted: false,
  attempts: 1,
  from_task: null,
  asked_by: { user: { id: "u1", name: "Ann" }, agent: null },
  preference: null,
  kb_document_id: null,
  kb_document_readable: false,
  created_at: "2026-12-24T10:00:00Z",
  answered_at: null,
  can_answer: false,
  can_approve: false,
  can_withdraw: false,
  human_reason: { code: "all_tried", text: "Every agent of SW has tried.", short: "" },
  can_retry: false,
  can_assign: false,
  resends_left: 3,
  resent_by: null,
  source: "web",
  run_log: [
    {
      agent: "sw-claude",
      program: "claude_code",
      text: "Refused before starting: the worktree's git state could not be checked.",
      counted: false,
      retry: 1,
    },
    { agent: "sw-omp", program: "omp", text: "Couldn't call MegooColab's tools (eval denied).", counted: true, retry: null },
  ],
};

const NOTE = "Runs refused or dropped before the agent answered are sent again and don't count as a try.";

function wrap(ui: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("RunLog", () => {
  it("lists what each run did, with its agent, program and tag", () => {
    render(<RunLog question={Q} />);
    const log = screen.getByRole("region", { name: "What each run did" });
    expect(within(log).getByRole("heading", { name: "What each run did" })).toBeInTheDocument();
    const rows = within(log).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("sw-claude")).toBeInTheDocument();
    expect(within(rows[0]).getByText("Claude Code")).toBeInTheDocument();
    expect(
      within(rows[0]).getByText("Refused before starting: the worktree's git state could not be checked."),
    ).toBeInTheDocument();
    expect(within(rows[0]).getByText("Not a try · system retry 1 of 5")).toBeInTheDocument();
    expect(within(rows[1]).getByText("sw-omp")).toBeInTheDocument();
    expect(within(rows[1]).getByText("OMP")).toBeInTheDocument();
    expect(within(rows[1]).getByText("Couldn't call MegooColab's tools (eval denied).")).toBeInTheDocument();
    expect(within(rows[1]).getByText("Try")).toBeInTheDocument();
    expect(screen.queryByText(NOTE)).toBeNull();
  });

  it("says while the question is queued that refused runs don't count", () => {
    render(<RunLog question={{ ...Q, status: "queued", human_reason: null, run_log: [Q.run_log[0]] }} />);
    const log = screen.getByRole("region", { name: "What each run did" });
    expect(within(log).getByText(NOTE)).toBeInTheDocument();
  });

  it("draws nothing for an empty run log", () => {
    const { container } = render(<RunLog question={{ ...Q, run_log: [] }} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("is on the question page under the status, above why it went to a person", () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("[]", { status: 200 })));
    wrap(<QuestionView question={Q} />);
    const log = screen.getByRole("region", { name: "What each run did" });
    const reason = screen.getByText("Every agent of SW has tried.");
    expect(log.compareDocumentPosition(reason) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});
