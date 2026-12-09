import { readFileSync } from "node:fs";
import { join } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CATALOG_ID } from "@/components/a2ui/catalog";
import { ActivityThread } from "@/components/task/ActivityThread";
import type { ActivityCard, ActivityItem } from "@/lib/types";

const actor = {
  id: "u1",
  email: "a@x.io",
  name: "Ahmed Ali",
  role: "member" as const,
  status: "active" as const,
  must_change_password: false,
  totp_enabled: false,
};

const items: ActivityItem[] = [
  { type: "event", id: "e1", at: "2026-10-22T10:00:00Z", actor, kind: "created", data: {} },
  { type: "comment", id: "c1", at: "2026-10-22T10:01:00Z", actor, body_md: "Looks **good**", edited_at: null },
  { type: "event", id: "e2", at: "2026-10-22T10:02:00Z", actor, kind: "status_changed", data: { from_column: "c1", to_column: "c3", to_category: "review" } },
  { type: "event", id: "e3", at: "2026-10-22T10:03:00Z", actor, kind: "assigned", data: { from: null, to: "u2" } },
  { type: "event", id: "e4", at: "2026-10-22T10:04:00Z", actor, kind: "agent_stage_entered", data: {} },
];

describe("ActivityThread", () => {
  const columnNames = new Map([["c3", "In Review"]]);
  const userNames = new Map([["u2", "Sara Kim"]]);

  it("renders comments and readable events in order", () => {
    render(<ActivityThread items={items} columnNames={columnNames} userNames={userNames} />);
    const rows = screen.getAllByRole("listitem").map((li) => li.textContent);
    expect(rows[0]).toContain("Ahmed Ali created this task");
    expect(rows[1]).toContain("Looks good");
    expect(screen.getByText("good").tagName).toBe("STRONG");
    expect(rows[2]).toContain("Ahmed Ali moved this to In Review");
    expect(rows[3]).toContain("Ahmed Ali assigned this to Sara Kim");
    expect(rows[4]).toContain("Ahmed Ali agent_stage_entered");
  });

  it("describes questions to other projects", () => {
    const asked: ActivityItem = { type: "event", id: "e8", at: "2026-10-22T10:07:00Z", actor, kind: "question_asked", data: { question_id: "q1", target_key: "QBB", number: 1 } };
    const followUp: ActivityItem = { type: "event", id: "e10", at: "2026-10-22T10:09:00Z", actor, kind: "question_asked", data: { question_id: "q2", target_key: "QBB", number: 4, follow_up_of_number: 3 } };
    const answered: ActivityItem = { type: "event", id: "e9", at: "2026-10-22T10:08:00Z", actor, kind: "question_answered", data: { question_id: "q1", target_key: "QBB", number: 1 } };
    render(<ActivityThread items={[asked, answered, followUp]} columnNames={columnNames} userNames={userNames} />);
    const rows = screen.getAllByRole("listitem").map((li) => li.textContent);
    expect(rows[0]).toContain("Ahmed Ali asked QBB a question (Q1)");
    expect(rows[1]).toContain("QBB answered Q1");
    expect(rows[1]).not.toContain("Ahmed Ali");
    expect(rows[2]).toContain("Ahmed Ali asked QBB a follow-up to Q3 (Q4)");
  });

  it("says a question was sent back to the asked project's agents", () => {
    const toAny: ActivityItem = { type: "event", id: "e11", at: "2026-10-22T10:10:00Z", actor, kind: "question_resent", data: { question_id: "q7", target_key: "SLW", number: 7, agent_name: null } };
    const toOne: ActivityItem = { type: "event", id: "e12", at: "2026-10-22T10:11:00Z", actor, kind: "question_resent", data: { question_id: "q7", target_key: "SLW", number: 7, agent_name: "slw-omp" } };
    render(<ActivityThread items={[toAny, toOne]} columnNames={columnNames} userNames={userNames} />);
    const rows = screen.getAllByRole("listitem").map((li) => li.textContent);
    expect(rows[0]).toContain("Ahmed Ali sent Q7 back to SLW's agents");
    expect(rows[1]).toContain("Ahmed Ali asked slw-omp to answer Q7");
  });

  it("says an agent was assigned, not that the task was unassigned", () => {
    const toAgent: ActivityItem = { type: "event", id: "e7", at: "2026-10-22T10:06:00Z", actor, kind: "assigned", data: { from: null, to: null, to_agent: "a1" } };
    render(<ActivityThread items={[toAgent]} columnNames={columnNames} userNames={userNames} agentNames={new Map([["a1", "Ahmed's Claude Code"]])} />);
    expect(screen.getByRole("listitem").textContent).toContain("Ahmed Ali assigned this to Ahmed's Claude Code");
  });

  it("never renders raw HTML from comments", () => {
    const evil: ActivityItem = { type: "comment", id: "c9", at: "2026-10-22T10:05:00Z", actor, body_md: "<script>alert(1)</script><b>bold</b>", edited_at: null };
    const { container } = render(<ActivityThread items={[evil]} columnNames={columnNames} userNames={userNames} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
  });

  it("links a follow-up created on approval", () => {
    const created: ActivityItem = { type: "event", id: "e11", at: "2026-10-22T10:10:00Z", actor, kind: "follow_up_created",
      data: { key: "PAY-13", title: "Phase 2: refunds", task_id: "t13", type: "story", design_version: 2 } };
    render(<ActivityThread items={[created]} columnNames={columnNames} userNames={userNames} />);
    expect(screen.getByRole("listitem").textContent).toContain("Ahmed Ali created follow-up PAY-13: Phase 2: refunds");
    expect(screen.getByRole("link", { name: "PAY-13" })).toHaveAttribute("href", "/projects/PAY/board?task=PAY-13");
  });

  it("links a bug task created for a failing test", () => {
    const created: ActivityItem = { type: "event", id: "e12", at: "2026-11-20T10:10:00Z", actor, kind: "finish.bug_created",
      data: { key: "PAY-14", title: "Failing test: <b>x</b>", task_id: "t14", name: "<b>x</b>", kind: "base" } };
    render(<ActivityThread items={[created]} columnNames={columnNames} userNames={userNames} />);
    expect(screen.getByRole("listitem").textContent).toContain("Ahmed Ali created bug PAY-14 for the failing test <b>x</b>");
    expect(screen.getByRole("link", { name: "PAY-14" })).toHaveAttribute("href", "/projects/PAY/board?task=PAY-14");
    expect(document.body.querySelector("b")).toBeNull();
  });

  it("marks edited comments", () => {
    const edited: ActivityItem = { ...items[1], id: "c2", edited_at: "2026-10-22T11:00:00Z" };
    render(<ActivityThread items={[edited]} columnNames={columnNames} userNames={userNames} />);
    expect(screen.getByText("(edited)")).toBeInTheDocument();
  });
});

describe("ActivityThread agent events", () => {
  const agentEvent = (id: string, kind: string, data: Record<string, unknown>): ActivityItem => ({
    type: "event",
    id,
    at: "2026-10-22T10:00:00Z",
    actor: null,
    kind,
    data: { agent_id: "a1", run_id: "r1", ...data },
  });
  const render1 = (item: ActivityItem, agentNames = new Map([["a1", "Ann's Codex"]])) =>
    render(<ActivityThread items={[item]} columnNames={new Map()} userNames={new Map()} agentNames={agentNames} />);

  it("renders a file change with the agent's name", () => {
    render1(agentEvent("g1", "agent_file_change", { path: "src/a.ts", lines_added: 3, lines_removed: 1 }));
    expect(screen.getByRole("listitem").textContent).toContain("Ann's Codex changed src/a.ts (+3 −1)");
  });

  it("renders a denied permission", () => {
    render1(agentEvent("g2", "agent_permission", { tool_kind: "edit", title: "Write x.txt", decision: "denied", reason: "read_only" }));
    expect(screen.getByRole("listitem").textContent).toContain("Ann's Codex was denied: Write x.txt");
  });

  it("falls back to Agent when the agent is unknown", () => {
    render1(agentEvent("g3", "agent_run_started", {}), new Map());
    expect(screen.getByRole("listitem").textContent).toContain("Agent started working");
  });

  it("renders an agent's reply as Markdown, never as raw HTML", () => {
    const { container } = render1(agentEvent("g4", "agent_message", { text: "<b>hi</b> **x** and `code`\n\n- one\n- two" }));
    expect(container.querySelector("b")).toBeNull(); // raw HTML is never rendered
    expect(screen.getByText("x").tagName).toBe("STRONG");
    expect(screen.getByText("code").tagName).toBe("CODE");
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual(expect.arrayContaining(["one", "two"]));
    // one size below a design or plan, marked as the agent's reply
    const reply = container.querySelector("[data-agent-reply]")!;
    expect(reply).toHaveTextContent("Ann's Codex");
    expect(reply.querySelector(".text-\\[13px\\]")).not.toBeNull();
  });

  it("joins the pieces of one reply into one message", () => {
    const chunks = [
      agentEvent("m1", "agent_message", { text: "two Knowledge Base pages describe a **check" }),
      agentEvent("m2", "agent_message", { text: "_transcript** step and \"Jev\" chec" }),
      agentEvent("m3", "agent_message", { text: "k that the code doesn't have." }),
    ];
    const { container } = render(
      <ActivityThread items={chunks} columnNames={new Map()} userNames={new Map()} agentNames={new Map([["a1", "Ann's Codex"]])} />,
    );
    const replies = container.querySelectorAll("[data-agent-reply]");
    expect(replies).toHaveLength(1);
    expect(replies[0]).toHaveTextContent(`two Knowledge Base pages describe a check_transcript step and "Jev" check that the code doesn't have.`);
    expect(screen.getByText("check_transcript").tagName).toBe("STRONG");
  });

  it("keeps replies apart across other events and other runs", () => {
    const list = [
      agentEvent("m1", "agent_message", { text: "Looking." }),
      agentEvent("t1", "agent_command", { command: "pytest", exit_code: 0 }),
      agentEvent("m2", "agent_message", { text: "Tests pass." }),
      agentEvent("m3", "agent_message", { text: "Next run.", run_id: "r2" }),
    ];
    const { container } = render(
      <ActivityThread items={list} columnNames={new Map()} userNames={new Map()} agentNames={new Map([["a1", "Ann's Codex"]])} />,
    );
    expect([...container.querySelectorAll("[data-agent-reply]")].map((r) => r.textContent)).toEqual([
      expect.stringContaining("Looking."), expect.stringContaining("Tests pass."), expect.stringContaining("Next run."),
    ]);
    // a status line stays a plain line
    expect(screen.getByText(/ran pytest → exit 0/).closest("[data-agent-reply]")).toBeNull();
  });

  it("says a run finished without repeating the reply the summary copies", () => {
    const reply = "I approved step 6 with **no findings**.\n\n- **Tests:** all nine hold\n- `201ea47` changes two files";
    const list = [
      agentEvent("m1", "agent_message", { text: reply.slice(0, 40) }),
      agentEvent("m2", "agent_message", { text: reply.slice(40) }),
      agentEvent("f1", "agent_run_completed", { summary: reply.slice(40) }),
    ];
    const { container } = render(
      <ActivityThread items={list} columnNames={new Map()} userNames={new Map()} agentNames={new Map([["a1", "Ann's Codex"]])} />,
    );
    expect(container.querySelectorAll("[data-agent-reply]")).toHaveLength(1);
    const rows = [...container.querySelectorAll("ol > li")].map((li) => li.textContent ?? "");
    expect(rows[1]).toMatch(/^Ann's Codex finished/);
    expect(rows[1]).not.toContain("Tests");
    expect(container.textContent).not.toContain("**");
    expect(container.textContent).not.toContain("`");
  });

  it("shows a summary that is not in the thread as Markdown under the finished line", () => {
    const { container } = render1(agentEvent("f2", "agent_run_completed", { summary: "Fixed the **timezone** bug in `format_date()`:\n\n- one\n- two" }));
    const row = container.querySelector("ol > li")!;
    expect(row.textContent).toMatch(/^Ann's Codex finished/);
    expect(within(row as HTMLElement).getByText("timezone").tagName).toBe("STRONG");
    expect(within(row as HTMLElement).getByText("format_date()").tagName).toBe("CODE");
    expect(row.querySelector("[data-run-summary]")).not.toBeNull();
    expect(row.textContent).not.toContain("**");
  });

  it("never renders raw HTML from a run's summary", () => {
    const { container } = render1(agentEvent("f3", "agent_run_completed", { summary: "<b>hi</b> <script>x()</script>" }));
    expect(container.querySelector("b")).toBeNull();
    expect(container.querySelector("script")).toBeNull();
  });

  it("checks a summary against the replies of its own run only", () => {
    const list = [
      agentEvent("m1", "agent_message", { text: "Done **here**.", run_id: "r0" }),
      agentEvent("f4", "agent_run_completed", { summary: "Done **here**." }),
    ];
    const { container } = render(
      <ActivityThread items={list} columnNames={new Map()} userNames={new Map()} agentNames={new Map([["a1", "Ann's Codex"]])} />,
    );
    expect(container.querySelector("[data-run-summary]")).not.toBeNull();
  });

  it("links a task the agent created from the chat", () => {
    render1(agentEvent("t1", "agent_task_created", { key: "PAY-42", title: "Retry webhook deliveries", task_id: "t42" }));
    const row = screen.getByRole("listitem");
    expect(row.textContent).toContain("Ann's Codex created PAY-42: Retry webhook deliveries");
    expect(screen.getByRole("link", { name: "PAY-42" })).toHaveAttribute("href", "/projects/PAY/board?task=PAY-42");
  });

  it("says work left uncommitted went back to its agent to commit", () => {
    const sentBack: ActivityItem = { type: "event", id: "u1", at: "2026-10-22T10:00:00Z", actor: null, kind: "workflow.uncommitted",
      data: { role: "final_fix", step: null } };
    const step: ActivityItem = { ...sentBack, id: "u2", data: { role: "implement", step: 3 } };
    render(<ActivityThread items={[sentBack, step]} columnNames={new Map()} userNames={new Map()} />);
    const rows = screen.getAllByRole("listitem").map((li) => li.textContent);
    expect(rows[0]).toContain("The fix round left its changes uncommitted: sent back to its agent to commit them");
    expect(rows[1]).toContain("Step 3 left its changes uncommitted: sent back to its agent to commit them");
  });

  describe("on every screen, the text gets the full width", () => {
    const time = new Date("2026-10-22T10:00:00Z").toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
    // one time per row, in the line, shown at every width: no column on the right takes width from the text
    const onlyTime = (row: Element) => {
      const all = row.querySelectorAll("[data-time]");
      expect(all).toHaveLength(1);
      expect(all[0].className).not.toMatch(/(^|\s)(max-)?sm:hidden/);
      return all[0];
    };

    it("puts an agent reply's time beside the name, and its box reaches under the dot", () => {
      const { container } = render1(agentEvent("p1", "agent_message", { text: "Release **done**.\n\n- one" }));
      const reply = container.querySelector("[data-agent-reply]")!;
      const t = onlyTime(reply);
      expect(t).toHaveTextContent(`· ${time}`);
      expect(t.parentElement).toHaveTextContent(`Ann's Codex · ${time}`); // on the name's line
      const box = reply.querySelector(".border-cyan")!;
      expect(box).toHaveClass("-ml-3.5");
      expect(box.className).not.toMatch(/max-sm:/);
    });

    it("puts an event's time at the end of its line, above a summary box that reaches under the dot", () => {
      const { container } = render1(agentEvent("p2", "agent_run_completed", { summary: "Fixed the **bug**." }));
      const t = onlyTime(screen.getByRole("listitem"));
      const box = container.querySelector("[data-run-summary]")!;
      expect(t.compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy(); // the time comes first
      expect(box).toHaveClass("-ml-3.5");
    });

    it("puts a pull request line's time at the end of its line, above its excerpt", () => {
      const item: ActivityItem = {
        type: "event", id: "p3", at: "2026-10-22T10:00:00Z", actor: null, kind: "git.commented",
        data: { actor: { login: "sara", name: "Sara Kim" }, excerpt: "Please rename this.", pr: { number: 7, url: "https://github.com/o/r/pull/7" } },
      };
      render(<ActivityThread items={[item]} columnNames={new Map()} userNames={new Map()} />);
      const t = onlyTime(screen.getByRole("listitem"));
      const excerpt = screen.getByText("Please rename this.").closest("[data-git-excerpt]")!;
      expect(t.compareDocumentPosition(excerpt) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(excerpt).toHaveClass("-ml-5");
    });
  });

  it("marks an epic the agent created as an epic", () => {
    render1(agentEvent("t2", "agent_task_created", { key: "PAY-31", title: "Checkout v2", task_id: "t31", type: "epic" }));
    expect(screen.getByRole("listitem").textContent).toContain("Ann's Codex created PAY-31: Checkout v2epic");
  });

  it("describes each board change the agent made from the chat, with links", () => {
    const cases: [Record<string, unknown>, string, [string, string][]][] = [
      [{ action: "epic_set", key: "PAY-14", title: "Card retries", epic: "PAY-31" }, "Ann's Codex put PAY-14 under the epic PAY-31",
        [["PAY-14", "/projects/PAY/board?task=PAY-14"], ["PAY-31", "/projects/PAY/board?task=PAY-31"]]],
      [{ action: "epic_set", key: "PAY-14", title: "Card retries", epic: null }, "Ann's Codex took PAY-14 out of its epic", [["PAY-14", "/projects/PAY/board?task=PAY-14"]]],
      [{ action: "task_changed", key: "PAY-14", title: "Card retries", fields: ["priority", "story_points", "description_md"] },
        "Ann's Codex changed PAY-14: priority, story points, description", [["PAY-14", "/projects/PAY/board?task=PAY-14"]]],
      [{ action: "task_moved", key: "PAY-14", title: "Card retries", column: "Done" }, "Ann's Codex moved PAY-14 to Done", [["PAY-14", "/projects/PAY/board?task=PAY-14"]]],
      [{ action: "task_deleted", key: "PAY-9", title: "Card retries time out" }, "Ann's Codex deleted PAY-9: Card retries time out", []],
      [{ action: "sprint_created", project: "PAY", sprint: "Sprint 12", start: "2026-11-16", end: "2026-11-27" },
        "Ann's Codex created the sprint Sprint 12 (16 – 27 Nov)", [["Sprint 12", "/projects/PAY/backlog"]]],
      [{ action: "sprint_created", project: "PAY", sprint: "Sprint 13", start: "2026-11-30", end: "2026-12-11" },
        "created the sprint Sprint 13 (30 Nov – 11 Dec)", [["Sprint 13", "/projects/PAY/backlog"]]],
      [{ action: "sprint_changed", project: "PAY", sprint: "Sprint 12" }, "Ann's Codex changed the sprint Sprint 12", [["Sprint 12", "/projects/PAY/backlog"]]],
      [{ action: "sprint_started", project: "PAY", sprint: "Sprint 12" }, "Ann's Codex started the sprint Sprint 12", [["Sprint 12", "/projects/PAY/backlog"]]],
      [{ action: "sprint_completed", project: "PAY", sprint: "Sprint 12" }, "Ann's Codex completed the sprint Sprint 12", [["Sprint 12", "/projects/PAY/backlog"]]],
      [{ action: "sprint_deleted", project: "PAY", sprint: "Sprint 12" }, "Ann's Codex deleted the sprint Sprint 12", []],
      [{ action: "sprint_set", project: "PAY", key: "PAY-14", title: "Card retries", sprint: "Sprint 12" }, "Ann's Codex added PAY-14 to Sprint 12",
        [["PAY-14", "/projects/PAY/board?task=PAY-14"], ["Sprint 12", "/projects/PAY/backlog"]]],
      [{ action: "sprint_set", project: "PAY", key: "PAY-14", title: "Card retries", sprint: null }, "Ann's Codex took PAY-14 out of its sprint",
        [["PAY-14", "/projects/PAY/board?task=PAY-14"]]],
    ];
    for (const [data, text, links] of cases) {
      const { unmount } = render1(agentEvent("b", "agent_board_changed", data));
      const row = screen.getByRole("listitem");
      expect(row.textContent).toContain(text);
      expect(within(row).queryAllByRole("link").map((a) => [a.textContent, a.getAttribute("href")])).toEqual(links);
      unmount();
    }
  });

  it("strikes out a task the agent deleted", () => {
    render1(agentEvent("b", "agent_board_changed", { action: "task_deleted", key: "PAY-9", title: "Card retries time out" }));
    expect(screen.getByText("PAY-9").tagName).toBe("S");
  });

  it("links a change an agent made from a chat back to that chat", () => {
    const changed: ActivityItem = { type: "event", id: "e11", at: "2026-10-22T10:10:00Z", actor, kind: "field_changed",
      data: { field: "priority", from: "low", to: "high", chat: { id: "ch1", title: "Sprint planning" } } };
    render(<ActivityThread items={[changed]} columnNames={new Map()} userNames={new Map()} />);
    expect(screen.getByRole("listitem").textContent).toContain("Ahmed Ali changed priority to high · from the chat Sprint planning");
    expect(screen.getByRole("link", { name: "Sprint planning" })).toHaveAttribute("href", "/chats/ch1");
  });

  it("describes the other agent kinds", () => {
    const cases: [string, Record<string, unknown>, string][] = [
      ["agent_run_queued", {}, "queued a run"],
      ["agent_plan", { entries: [{}, {}] }, "updated the plan (2 steps)"],
      ["agent_tool", { title: "Read a.ts", status: "completed" }, "Read a.ts (completed)"],
      ["agent_command", { command: "pytest", exit_code: 1 }, "ran pytest → exit 1"],
      ["agent_model", { value: "opus", name: "Opus 4.7" }, "used the model Opus 4.7"],
      ["agent_model", { value: "opus" }, "used the model opus"],
      ["agent_model", { value: "opus", name: "Opus 5.5", effort: "high", effort_name: "High" }, "used the model Opus 5.5 with High effort"],
      ["agent_model", { value: "opus", name: "Opus 5.5", effort: "default", effort_name: "Default" }, "used the model Opus 5.5 with its default effort"],
      ["agent_run_failed", { reason: "effort_unavailable" }, "failed: the effort chosen for this agent isn't available for its model — pick another on My agents"],
      ["agent_run_failed", { reason: "model_unavailable" }, "failed: the model chosen for this agent isn't available — pick another on My agents"],
      ["agent_run_completed", {}, "Ann's Codex finished"],
      ["agent_run_failed", { reason: "runner_disconnected" }, "failed: the runner disconnected"],
      ["agent_run_cancelled", {}, "was cancelled"],
      ["agent_run_cancelled", { reason: "runner_unauthorized" }, "was cancelled: the runner's token was revoked"],
    ];
    for (const [kind, data, text] of cases) {
      const { unmount } = render1(agentEvent("x", kind, data));
      expect(screen.getByRole("listitem").textContent).toContain(text);
      unmount();
    }
  });
});

describe("ActivityThread run outcomes", () => {
  const event = (kind: string, data: Record<string, unknown>, who: ActivityItem["actor"] = null): ActivityItem => ({
    type: "event",
    id: "r",
    at: "2026-10-22T10:00:00Z",
    actor: who,
    kind,
    data: { agent_id: "a1", run_id: "r1", ...data },
  });
  const text = (item: ActivityItem) => {
    render(<ActivityThread items={[item]} columnNames={new Map()} userNames={new Map()} agentNames={new Map([["a1", "Ann's Codex"]])} />);
    return screen.getByRole("listitem").textContent ?? "";
  };

  it("says a person cancelled the run, not that they were cancelled", () => {
    const row = text(event("agent_run_cancelled", {}, actor));
    expect(row).toContain("Ahmed Ali cancelled the run");
    expect(row).not.toContain("was cancelled");
  });

  it("drops the exit part of a command without an exit code", () => {
    const row = text(event("agent_command", { command: "pytest", exit_code: null }));
    expect(row).toContain("Ann's Codex ran pytest");
    expect(row).not.toContain("exit");
  });

  it.each([
    ["runner_disconnected", "the runner disconnected"],
    ["runner_unauthorized", "the runner's token was revoked"],
    ["owner_deactivated", "the owner was deactivated"],
    ["user_deactivated", "the owner or requester was deactivated"],
    ["owner_lost_access", "the owner lost access to this project"],
    ["busy", "the agent was busy"],
    ["agent_error", "the agent hit an error"],
    ["not_bound", "the agent isn't set up for this project"],
    ["agent_not_bound", "the agent isn't set up for this project"],
    ["brand_new_code", "brand new code"],
  ])("explains the failure reason %s", (reason, friendly) => {
    expect(text(event("agent_run_failed", { reason }))).toContain(`Ann's Codex failed: ${friendly}`);
  });
});

describe("ActivityThread paging", () => {
  it("offers to load earlier activity when there is more", () => {
    const onLoadEarlier = vi.fn();
    render(<ActivityThread items={[]} columnNames={new Map()} userNames={new Map()} hasMore onLoadEarlier={onLoadEarlier} />);
    fireEvent.click(screen.getByRole("button", { name: "Load earlier activity" }));
    expect(onLoadEarlier).toHaveBeenCalled();
  });

  it("hides the button when everything is loaded", () => {
    render(<ActivityThread items={[]} columnNames={new Map()} userNames={new Map()} />);
    expect(screen.queryByRole("button", { name: "Load earlier activity" })).not.toBeInTheDocument();
  });
});

describe("ActivityThread workflow events", () => {
  const names = { columnNames: new Map([["c3", "Review"]]), userNames: new Map<string, string>() };
  const ev = (id: string, kind: string, data: Record<string, unknown>, withActor = false): ActivityItem => ({
    type: "event", id, at: "2026-10-25T10:00:00Z", actor: withActor ? actor : null, kind, data,
  });
  const rows = (list: ActivityItem[]) => {
    render(<ActivityThread items={list} taskKey="PAY-1" {...names} />);
    return screen.getAllByRole("listitem");
  };

  it("tells of shown mockups and recorded decisions as sentences of their own", () => {
    const list = rows([
      ev("m", "mockup.shown", { version: 3, title: "Settings" }),
      ev("d", "decision.recorded", { step: 2, stage: "build", decision: "Used a map" }),
      ev("f", "decision.recorded", { step: null, stage: "done", decision: "Merged into develop" }),
    ]).map((li) => li.textContent);
    expect(list[0]).toContain("Mockup v3 shown: Settings");
    expect(list[0]).not.toContain("The agent");
    expect(list[1]).toContain("Decision on step 2: Used a map");
    expect(list[2]).toContain("Decision during Done: Merged into develop");
  });

  it("warns when step 1 finished without a test baseline", () => {
    const [row] = rows([ev("1", "build.no_baseline", {})]);
    expect(row.textContent).toContain("Step 1 finished without a test baseline: new failures won't be marked during Build");
    expect(row.textContent).not.toContain("The agent");
  });

  it("renders an enforcement violation in pink, with text", () => {
    const [row] = rows([ev("v1", "enforcement.violation", { stage: "brainstorm", role: "brainstorm" })]);
    expect(row.textContent).toContain("Enforcement violation during Brainstorm: the repository changed");
    expect(row.className).toContain("text-pink");
  });

  it("uses plain past-tense sentences", () => {
    const list = rows([
      ev("1", "document.submitted", { kind: "design", version: 2 }),
      ev("2", "document.approved", { kind: "plan", version: 1 }, true),
      ev("3", "step.approved", { step: 2 }),
      ev("4", "review.result", { scope: "step", step: 2, round: 1, verdict: "changes_requested", counts: { critical: 0, important: 1, minor: 2 } }),
      ev("5", "status_changed", { to_column: "c3", by: "workflow" }),
      ev("6", "workflow.escalated", { reason: "retries_exhausted" }),
      ev("7", "workflow.paused", { reason: "owner_deactivated" }),
      ev("8", "finish.reported", { outcome: "pull_request", branch: "megoo/PAY-1", pr_url: "javascript:alert(1)" }),
    ]).map((li) => li.textContent);
    expect(list[0]).toContain("The agent submitted design v2");
    expect(list[1]).toContain("Ahmed Ali approved the plan v1");
    expect(list[2]).toContain("Step 2 approved");
    expect(list[3]).toContain("Review of step 2 (round 1): changes requested — 1 important, 2 minor");
    expect(list[4]).toContain("Moved to Review by the workflow");
    expect(list[5]).toContain("The agent's runs failed 3 times in a row.");
    expect(list[6]).toContain("MegooColab paused the workflow (the agent's owner was deactivated)");
    expect(list[7]).toContain("Finish reported: opened a pull request on megoo/PAY-1");
    expect(screen.queryByRole("link", { name: "Open the pull request" })).toBeNull();
  });

  it("says when the board has no column for the workflow's move, and a plain manual pause", () => {
    const list = rows([
      ev("1", "workflow.no_column", { category: "review" }),
      ev("2", "workflow.paused", { reason: "manual" }, true),
    ]).map((li) => li.textContent);
    expect(list[0]).toContain("The board has no review column, so the card stayed where it was");
    expect(list[1]).toContain("Ahmed Ali paused the workflow");
    expect(list[1]).not.toContain("(manual)");
  });

  it("tells of failing tests at finish, known failures and an acceptance", () => {
    const failures = [{ name: "a", kind: "new" }, { name: "b", kind: "base" }, { name: "c", kind: "flaky" }];
    const list = rows([
      ev("1", "finish.tests_failed", { failures, failing_total: 4, delivered: true, start_branch: "develop" }),
      ev("2", "finish.known_failures", { failures: failures.slice(1), start_branch: "develop" }),
      ev("3", "finish.failures_accepted", { failures: failures.slice(0, 2), failing_total: 2, via: "card" }, true),
      ev("4", "finish.failures_accepted", { failures: [], failing_total: null, via: "card" }, true),
      ev("5", "finish.failures_accepted",
        { failures: ["t1", "t2", "t3", "t4", "t5", "t6", "t7"].map((name) => ({ name, kind: "new" })), failing_total: 7, via: "card" }, true),
    ]).map((li) => li.textContent);
    expect(list[0]).toContain("Tests failed at finish: 4 failing (1 new, 1 also fails on develop, 1 flaky, 1 not listed)");
    expect(list[0]).not.toContain("The agent");
    expect(list[1]).toContain("Finished with 2 known failing tests: 1 also fails on develop, 1 flaky");
    expect(list[1]).not.toContain("The agent");
    expect(list[2]).toContain("Ahmed Ali accepted 2 failing tests: a, b");
    expect(list[2]).not.toContain("answering");
    expect(list[3]).toContain("Ahmed Ali accepted the failing tests");
    expect(list[4]).toContain("Ahmed Ali accepted 7 failing tests: t1, t2, t3, t4, t5 and 2 more");
  });

  it("says when the failing tests were accepted by answering the agent's question", () => {
    const [row] = rows([
      ev("1", "finish.failures_accepted", { failures: [{ name: "a", kind: "new" }], failing_total: 1, via: "answer" }, true),
    ]);
    expect(row.textContent).toContain("Ahmed Ali accepted 1 failing test: a (by answering the agent's question)");
  });

  it("tells of a fix round at finish: the choice, its start, its review and a run without a commit", () => {
    const two = [{ name: "a", kind: "new" }, { name: "b", kind: "base" }];
    const twenty = Array.from({ length: 20 }, (_, i) => ({ name: `t${i}`, kind: "new" }));
    const list = rows([
      ev("1", "escalation.decided", { action: "fix", reason: "finish_tests_failed" }, true),
      ev("2", "finish.fix_started", { round: 1, of: 2, failures: two, failing_total: null }),
      ev("3", "finish.fix_started", { round: 2, of: 2, failures: two.slice(0, 1), failing_total: null }),
      ev("4", "finish.fix_started", { round: 1, of: 2, failures: twenty, failing_total: 25 }),
      ev("5", "review.result", { scope: "final", round: 3, verdict: "approved", counts: { critical: 0, important: 0, minor: 1 }, fix_round: 1 }),
      ev("6", "review.result", { scope: "final", round: 3, verdict: "changes_requested", counts: { critical: 0, important: 1, minor: 0 }, fix_round: 1 }),
      ev("7", "review.result", { scope: "final", round: 1, verdict: "approved", counts: { critical: 0, important: 0, minor: 0 } }),
      ev("8", "finish.fix_no_commit", { round: 1 }),
      ev("9", "workflow.escalated", { reason: "finish_fix_not_clean" }),
    ]).map((li) => li.textContent);
    expect(list[0]).toContain("Ahmed Ali chose a fix round");
    expect(list[1]).toContain("Fix round 1 of 2 started for 2 failing tests");
    expect(list[1]).not.toContain("The agent");
    expect(list[2]).toContain("Fix round 2 of 2 started for 1 failing test");
    expect(list[2]).not.toContain("1 failing tests");
    expect(list[3]).toContain("Fix round 1 of 2 started for 25 failing tests");
    expect(list[4]).toContain("Review of fix round 1: approved — 1 minor");
    expect(list[4]).not.toContain("(round");
    expect(list[5]).toContain("Review of fix round 1: changes requested — 1 important");
    expect(list[6]).toContain("Final review (round 1): approved");
    expect(list[7]).toContain("Fix round 1 changed no code: the finish runs again");
    expect(list[7]).not.toContain("The agent");
    expect(list[8]).toContain("The workflow needs a decision. The review of the fix round still had findings.");
  });

  it("links document events to the document section", () => {
    rows([ev("2", "document.approved", { kind: "plan", version: 1 }, true)]);
    expect(screen.getByRole("link", { name: "plan v1" })).toHaveAttribute("href", "#document-plan-v1");
  });

  it("renders a question item as a card", () => {
    const q: ActivityItem = {
      type: "question", id: "q1", at: "2026-10-25T10:00:00Z", actor: null,
      question: { id: "q1", body: "Which one?", choices: [], status: "withdrawn", mockup: null, answered_by: null, answer_choice: null, answer_text: null },
    };
    render(
      <QueryClientProvider client={new QueryClient()}>
        <ActivityThread items={[q]} taskKey="PAY-1" {...names} />
      </QueryClientProvider>,
    );
    expect(screen.getByText("Which one?")).toBeInTheDocument();
    expect(screen.getByText(/withdrawn/)).toBeInTheDocument();
  });

  describe("the mockup panel in a chat's thread", () => {
    const m = (v: number) => ({ id: `m${v}`, version: v, title: `Layout ${v}`, choices: [], created_at: "2026-10-25T10:00:00Z", from_question: false });
    const shown = (v: number) => ev(`m${v}`, "mockup.shown", { version: v, title: `Layout ${v}` });
    const state = { mockups: [m(1), m(2)] };
    const stubFetch = () =>
      vi.stubGlobal("fetch", vi.fn(async (url: string) => {
        const body = url.endsWith("/api/tasks/PAY-1/mockups")
          ? state.mockups
          : url.endsWith("/workflow")
            ? { can_act: true, needs: null, open_question_id: null, documents: [], steps: [] }
            : [];
        return new Response(JSON.stringify(body), { status: 200 });
      }));
    const renderThread = (list: ActivityItem[], mockupPanel?: number) => {
      stubFetch();
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      const thread = (l: ActivityItem[], p?: number) => (
        <QueryClientProvider client={client}>
          <ActivityThread items={l} taskKey="PAY-1" mockupPanel={p} {...names} />
        </QueryClientProvider>
      );
      const { rerender } = render(thread(list, mockupPanel));
      return { rerender: (l: ActivityItem[], p?: number) => rerender(thread(l, p)) };
    };

    const scrollIntoView = Element.prototype.scrollIntoView;
    afterEach(() => {
      state.mockups = [m(1), m(2)];
      Element.prototype.scrollIntoView = scrollIntoView;
      vi.unstubAllGlobals();
    });

    it("with mockupPanel, the newest shown mockup's row carries the panel and older rows have View", async () => {
      const scroll = vi.fn();
      Element.prototype.scrollIntoView = scroll;
      renderThread([shown(1), shown(2)], 2);
      const [first, second] = screen.getAllByRole("listitem");
      const group = await within(second).findByRole("group", { name: "Mockup versions" });
      expect(within(group).getByRole("button", { name: "v2" })).toHaveAttribute("aria-pressed", "true");
      expect(within(first).queryByRole("group", { name: "Mockup versions" })).toBeNull();
      fireEvent.click(within(first).getByRole("button", { name: "View mockup v1" }));
      expect(await within(group).findByRole("button", { name: "v1", pressed: true })).toBeInTheDocument();
      expect(scroll).toHaveBeenCalled();
    });

    it("without mockupPanel the rows are as today", () => {
      renderThread([shown(1), shown(2)]);
      expect(screen.queryByRole("group", { name: "Mockup versions" })).toBeNull();
      expect(screen.queryByRole("button", { name: /View mockup/ })).toBeNull();
      expect(screen.getAllByRole("listitem")[0].textContent).toContain("Mockup v1 shown: Layout 1");
    });

    it("a new panel version drops the picked one", async () => {
      const { rerender } = renderThread([shown(1), shown(2)], 2);
      await screen.findByRole("group", { name: "Mockup versions" });
      fireEvent.click(screen.getByRole("button", { name: "View mockup v1" }));
      expect(await screen.findByRole("button", { name: "v1", pressed: true })).toBeInTheDocument();
      state.mockups = [m(1), m(2), m(3)];
      rerender([shown(1), shown(2), shown(3)], 3);
      expect(await screen.findByRole("button", { name: "v3", pressed: true })).toBeInTheDocument();
    });
  });

  describe("messages for the agent", () => {
    const message =(to_agent: ActivityItem["to_agent"]): ActivityItem[] => [
      { type: "comment", id: "m1", at: "2026-10-22T10:05:00Z", actor: { ...actor, name: "Mo" }, body_md: "Use RetryPolicy", edited_at: null, to_agent },
    ];
    const base = { agent_id: "a1", agent_name: "laptop-claude", stage: null, error: null, delivered_at: null };
    const columnNames = new Map<string, string>();
    const userNames = new Map<string, string>();

    it.each([
      [{ ...base, state: "waiting" as const }, "waiting: goes to its next run"],
      [{ ...base, state: "waiting" as const, error: "boom" }, "couldn't be delivered (boom): goes to its next run"],
      [{ ...base, state: "sending" as const }, "sending…"],
      [{ ...base, state: "read_while_working" as const }, "read while working"],
      [{ ...base, state: "given_at_start" as const, stage: "plan" }, "given at the start of the plan run"],
    ])("shows %o as %s", (toAgent, text) => {
      render(<ActivityThread items={message(toAgent)} columnNames={columnNames} userNames={userNames} />);
      const row = screen.getByRole("listitem");
      expect(row.textContent).toContain("Mo → laptop-claude");
      expect(row.textContent).toContain(text);
      expect(row.textContent).toContain("Use RetryPolicy");
      expect(row.querySelector("[data-agent-message]")).not.toBeNull();
    });

    it("an ordinary comment has no agent heading", () => {
      render(<ActivityThread items={items} columnNames={columnNames} userNames={userNames} />);
      expect(screen.queryByText(/→/)).toBeNull();
    });
  });

  describe("images", () => {
    const img = (id: string, filename: string) => ({ id, filename, size: 1024 });

    it("shows a comment's images with it, and marks each item so it can be linked to", () => {
      const withImages: ActivityItem[] = [
        { type: "comment", id: "c9", at: "2026-10-22T10:01:00Z", actor, body_md: "See these", edited_at: null,
          images: [img("i1", "one.png"), img("i2", "two.png")] },
      ];
      const { container } = render(<ActivityThread items={withImages} columnNames={new Map()} userNames={new Map()} />);
      expect(screen.getByRole("button", { name: "Open one.png" })).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Open two.png" })).toBeInTheDocument();
      expect(container.querySelector("#activity-c9")).not.toBeNull();
    });

    it("shows a change request's images under it", () => {
      const rejected: ActivityItem[] = [
        { type: "event", id: "e9", at: "2026-10-22T10:01:00Z", actor, kind: "document.rejected",
          data: { kind: "design", version: 1, comment: "like this", document_id: "d1" }, images: [img("i3", "like.png")] },
      ];
      render(<ActivityThread items={rejected} columnNames={new Map()} userNames={new Map()} />);
      expect(screen.getByRole("button", { name: "Open like.png" })).toBeInTheDocument();
    });

    it("shows an answer's images with the answer", () => {
      const answered: ActivityItem[] = [
        { type: "question", id: "q9", at: "2026-10-22T10:01:00Z", actor: null, images: [img("i4", "this.png")],
          question: { id: "q9", body: "Which one?", choices: [], status: "answered", mockup: null,
                      answered_by: { id: "u1", name: "Ahmed Ali" }, answer_choice: null, answer_text: "this" } },
      ];
      render(
        <QueryClientProvider client={new QueryClient()}>
          <ActivityThread items={answered} columnNames={new Map()} userNames={new Map()} taskKey="PAY-1" />
        </QueryClientProvider>,
      );
      expect(screen.getByRole("button", { name: "Open this.png" })).toBeInTheDocument();
    });
  });

  it("tells when auto-start started a task or why it didn't, with no actor", () => {
    const expected = [
      "Started automatically after PAY-12 finished",
      "Started PAY-13 next",
      "Waiting for the pull request to merge before starting the next task",
      "No task to start next in Sprint 14",
      "Nothing started next: 1 agent task is already in progress (limit 1)",
      "Nothing started next: 2 agent tasks are already in progress (limit 2)",
      "Nothing started next: this task's work was not merged",
      "Nothing started next",
      "Couldn't start PAY-14: Ann can no longer use its agent",
      "Couldn't start PAY-14",
    ];
    const list = rows([
      ev("1", "auto_start.started", { after: "PAY-12" }),
      ev("2", "auto_start.started_next", { key: "PAY-13" }),
      ev("3", "auto_start.waiting_merge", {}),
      ev("4", "auto_start.nothing", { reason: "none_eligible", sprint: "Sprint 14" }),
      ev("5", "auto_start.nothing", { reason: "limit", count: 1, limit: 1 }),
      ev("6", "auto_start.nothing", { reason: "limit", count: 2, limit: 2 }),
      ev("7", "auto_start.nothing", { reason: "not_merged" }),
      ev("8", "auto_start.nothing", { reason: "no_starter" }),
      ev("9", "auto_start.skipped", { key: "PAY-14", reason: "cannot_use_agent", by: "Ann" }),
      ev("10", "auto_start.skipped", { key: "PAY-14", reason: "agent_not_bound" }),
    ]).map((li) => li.textContent ?? "");
    expect(list).toHaveLength(expected.length);
    list.forEach((text, i) => {
      expect(text).toContain(expected[i]);
      expect(text).not.toContain("The agent");
      expect(text).not.toContain("Someone");
    });
  });
});

describe("ActivityThread: a task sent back by its pull request", () => {
  const at = "2026-11-03T10:00:00Z";
  it("words the send-back, the fix and the stop", () => {
    const rows: ActivityItem[] = [
      { type: "event", id: "s1", at, actor: null, kind: "pr.sent_back",
        data: { pr_number: 42, by: "rev", kind: "review", round: 2, of: 3, excerpt: "Two things" } },
      { type: "event", id: "s2", at, actor: null, kind: "pr.sent_back",
        data: { pr_number: 42, by: "mo", kind: "fix_comment", round: 3, of: 3, excerpt: "/fix the timeout" } },
      { type: "event", id: "s5", at, actor: null, kind: "pr.sent_back",
        data: { pr_number: 42, by: "review-bot", kind: "merge_conflict", round: 1, of: 3, excerpt: "has conflicts" } },
      { type: "event", id: "s3", at, actor: null, kind: "pr.fix_pushed",
        data: { pr_number: 42, round: 2, of: 3, summary: "Added a **back-off** to `retry` <b>x</b>" } },
      { type: "event", id: "s4", at, actor, kind: "pr.send_back_cancelled", data: {} },
    ];
    const { container } = render(<ActivityThread items={rows} columnNames={new Map()} userNames={new Map()} />);
    const text = [...container.querySelectorAll("ol > li")].map((li) => li.textContent);
    expect(text[0]).toContain("Sent back to its agent: changes requested on PR #42 by rev (round 2 of 3)");
    expect(text[1]).toContain("Sent back to its agent: /fix on PR #42 by mo (round 3 of 3)");
    expect(text[2]).toContain("Sent back to its agent: merge conflict on PR #42 (round 1 of 3)");
    expect(text[3]).toContain("Fixed and pushed to PR #42 (round 2 of 3)");
    expect(container.querySelector("b")).toBeNull();
    expect(screen.getByText("back-off").tagName).toBe("STRONG");
    expect(screen.getByText("retry").tagName).toBe("CODE");
    expect(text[3]).not.toContain("**");
    expect(text[4]).toContain("Ahmed Ali stopped the fix: back to waiting for the merge");
    expect(text[0]).not.toContain("Someone");
  });
});

describe("ActivityThread: the agent's review of the pull request", () => {
  const at = "2026-11-03T11:00:00Z";
  const reviewed = (data: Record<string, unknown>): ActivityItem => ({
    type: "event", id: String(Math.random()), at, actor: null, kind: "pr.agent_reviewed",
    data: { pr_number: 42, agent_name: "review-bot", agent_id: "a9", summary: "Two <b>things</b>", findings: 3, ...data },
  });
  it("says what the reviewer decided, led by the agent with its tag", () => {
    render(<ActivityThread columnNames={new Map()} userNames={new Map()} items={[
      reviewed({ verdict: "approved", merged: true }),
      reviewed({ verdict: "approved", merged: false, merge_error: "Required review missing" }),
      reviewed({ verdict: "changes_requested", merged: false }),
    ]} />);
    const rows = screen.getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("review-bot");
    expect(within(rows[0]).getByText("agent")).toBeInTheDocument();
    expect(rows[0]).toHaveTextContent("approved PR #42 and merged it");
    expect(rows[1]).toHaveTextContent("approved PR #42 (not merged: Required review missing)");
    expect(rows[2]).toHaveTextContent("requested changes on PR #42 · 3 findings");
    expect(within(rows[2]).getByText("Two <b>things</b>")).toBeInTheDocument();
    expect(rows[2]).not.toHaveTextContent("Someone");
  });
});

describe("ActivityThread cards", () => {
  const example = JSON.parse(
    readFileSync(join(process.cwd(), "..", "backend", "app", "a2ui", "card_example.json"), "utf8"),
  ) as { components: Record<string, unknown>[]; data: Record<string, unknown> };
  const card = (agent: ActivityCard["agent"] = { id: "a1", name: "laptop-claude" }): ActivityCard => ({
    id: "k1",
    title: "Test results",
    text: "412 passed, 3 failed (2 new). Failing: MC-181, MC-182.",
    surface: {
      version: "1.0",
      createSurface: {
        surfaceId: "card-0123456789ab", catalogId: CATALOG_ID, components: example.components, dataModel: example.data,
      },
    },
    agent,
  });
  const cardItem = (c = card(), actor: ActivityItem["actor"] = null): ActivityItem => ({
    type: "card", id: "k1", at: "2026-11-20T10:01:00Z", actor, card: c,
  });
  const render1 = (list: ActivityItem[]) =>
    render(<ActivityThread items={list} columnNames={new Map()} userNames={new Map()} agentNames={new Map([["a1", "laptop-claude"]])} />);

  afterEach(() => {
    vi.doUnmock("@a2ui/react");
    vi.resetModules();
    vi.restoreAllMocks();
  });

  it("draws a card item with its title", async () => {
    const { container } = render1([cardItem()]);
    const row = container.querySelector("[data-card]")!;
    expect(row).toHaveTextContent("laptop-claude showed a card");
    const drawn = container.querySelector<HTMLElement>("[data-thread-card]")!;
    expect(within(drawn).getByRole("heading", { name: "Test results" })).toBeInTheDocument();
    expect(await within(drawn).findByRole("group", { name: "Passed" })).toHaveTextContent("412");
    // the text stands in only where the card can't be drawn
    expect(drawn).not.toHaveTextContent("412 passed, 3 failed");
  });

  it("a TaskLink points at the board address", async () => {
    render1([cardItem()]);
    expect(await screen.findByRole("link", { name: /MC-181/ })).toHaveAttribute("href", "/projects/MC/board?task=MC-181");
  });

  it("a person's card names the person", () => {
    const { container, unmount } = render1([cardItem(card(null), actor)]);
    expect(container.querySelector("[data-card]")).toHaveTextContent("Ahmed Ali showed a card");
    unmount();
    const again = render1([cardItem(card(null))]);
    expect(again.container.querySelector("[data-card]")).toHaveTextContent("Agent showed a card");
  });

  it("a card between two reply pieces splits the reply", () => {
    const piece = (id: string, text: string): ActivityItem => ({
      type: "event", id, at: "2026-11-20T10:00:00Z", actor: null, kind: "agent_message", data: { agent_id: "a1", run_id: "r1", text },
    });
    const { container } = render1([piece("m1", "Here "), cardItem(), piece("m2", "are")]);
    const rows = [...container.querySelectorAll("ol > li")];
    expect(rows.map((li) => li.hasAttribute("data-agent-reply") ? "reply" : li.hasAttribute("data-card") ? "card" : "?"))
      .toEqual(["reply", "card", "reply"]);
    expect(rows[0]).toHaveTextContent("Here");
    expect(rows[2]).toHaveTextContent("are");
  });

  it("the fallback shows the text", async () => {
    vi.resetModules();
    vi.doMock("@a2ui/react", () => {
      throw new Error("chunk failed to load");
    });
    const { ActivityThread: Thread } = await import("@/components/task/ActivityThread");
    render(<Thread items={[cardItem()]} columnNames={new Map()} userNames={new Map()} />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("412 passed, 3 failed (2 new). Failing: MC-181, MC-182.");
    expect(alert).toHaveTextContent("This card couldn't be drawn. This is its text.");
    expect(screen.getByRole("heading", { name: "Test results" })).toBeInTheDocument();
  });
});
