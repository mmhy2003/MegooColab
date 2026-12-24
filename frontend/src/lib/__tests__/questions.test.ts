import { describe, expect, it } from "vitest";

import { type Question, statusLine, waitingAgent, waitStatusLine } from "@/lib/questions";

const queued = (preference: Question["preference"]): Question => ({
  id: "q1",
  ref: "PAY-Q1",
  target: { id: "p1", key: "PAY", name: "Payments" },
  title: "How are webhooks signed?",
  body: "How are webhooks signed?",
  context: "",
  status: "queued",
  answer_md: null,
  citations: [],
  answer_source: null,
  answered_by: { user: null, agent: null },
  answering: null,
  draft: null,
  reject_reason: null,
  redacted: false,
  attempts: 0,
  from_task: null,
  asked_by: { user: { id: "u1", name: "Ann" }, agent: null },
  preference,
  kb_document_id: null,
  kb_document_readable: false,
  created_at: "2026-10-26T10:00:00Z",
  answered_at: null,
  can_answer: false,
  can_approve: false,
  can_withdraw: false,
  human_reason: null,
  can_retry: false,
  can_assign: false,
  resends_left: 3,
  resent_by: null,
  source: "web",
  run_log: [],
});

const slwOmp = { id: "a1", name: "slw-omp" };

describe("statusLine", () => {
  it("a queued question that waits for one agent names it", () => {
    const q = queued({ agent: slwOmp, program: null, if_busy: "wait" });
    expect(waitingAgent(q)).toBe("slw-omp");
    expect(statusLine(q)).toBe("Waiting for slw-omp");
  });

  it("a queued question that may go to another agent waits for a runner", () => {
    const q = queued({ agent: slwOmp, program: null, if_busy: "another" });
    expect(waitingAgent(q)).toBeNull();
    expect(statusLine(q)).toBe("Waiting for a runner of PAY");
    expect(statusLine(queued(null))).toBe("Waiting for a runner of PAY");
  });
});

describe("waitStatusLine", () => {
  it("names the agent a queued question waits for", () => {
    expect(waitStatusLine("queued", "SLW", "slw-omp")).toBe("waiting for slw-omp");
  });

  it("without an agent, waits for any agent of the project", () => {
    expect(waitStatusLine("queued", "SLW")).toBe("waiting for an agent of SLW");
    expect(waitStatusLine("queued", "SLW", null)).toBe("waiting for an agent of SLW");
    expect(waitStatusLine("needs_human", "SLW", "slw-omp")).toBe("waiting for a person at SLW");
  });
});
