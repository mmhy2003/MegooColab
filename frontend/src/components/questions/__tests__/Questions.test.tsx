import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AnswerForm } from "@/components/questions/AnswerForm";
import { AskQuestion } from "@/components/questions/AskQuestion";
import { DraftReview } from "@/components/questions/DraftReview";
import { QuestionView } from "@/components/questions/QuestionView";
import { TaskQuestions, WaitingBadge } from "@/components/questions/TaskQuestions";
import QuestionsPage from "@/app/(app)/questions/page";
import { invalidationsFor } from "@/lib/realtime";
import type { Question } from "@/lib/questions";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => "/questions",
  useSearchParams: () => new URLSearchParams(),
}));

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function wrap(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const nobody = { user: null, agent: null };
const Q: Question = {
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
  answered_by: nobody,
  answering: null,
  draft: null,
  reject_reason: null,
  redacted: false,
  attempts: 0,
  from_task: null,
  asked_by: { user: { id: "u1", name: "Ann" }, agent: null },
  preference: null,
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
};
const AGENT = { user: { id: "u2", name: "Bob" }, agent: { id: "a1", name: "Bob's Claude" } };

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AskQuestion", () => {
  it("shows suggestions before asking and asks anyway", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/questions/targets") return json([{ key: "PAY", name: "Payments" }]);
      if (url === "/api/questions/suggest")
        return json([
          { kind: "kb", id: "d1", title: "Q3: Webhook signing", snippet: "HMAC", link: "/kb/doc/d1" },
          { kind: "question", id: "q7", title: "PAY-Q7: Signing?", snippet: "HMAC", link: "/questions/q7" },
        ]);
      if (url === "/api/questions" && init?.method === "POST") return json({ question: Q, suggestions: [] }, 201);
      return json([]);
    });
    vi.stubGlobal("fetch", fetchMock);
    const onAsked = vi.fn();
    wrap(<AskQuestion taskKey="WEB-4" onAsked={onAsked} />);
    await screen.findByRole("option", { name: "PAY — Payments" });
    fireEvent.change(screen.getByLabelText("Project"), { target: { value: "PAY" } });
    fireEvent.change(screen.getByLabelText("Question"), { target: { value: "How are webhooks signed?" } });
    fireEvent.click(screen.getByRole("button", { name: "Check for existing answers" }));
    const link = await screen.findByRole("link", { name: "Q3: Webhook signing" });
    expect(link).toHaveAttribute("href", "/kb/doc/d1");
    expect(screen.getByRole("link", { name: "PAY-Q7: Signing?" }).nextSibling).toHaveTextContent("Earlier answer");
    expect(fetchMock.mock.calls.some(([u]) => u === "/api/questions")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Ask anyway" }));
    await waitFor(() => expect(onAsked).toHaveBeenCalledWith("q1"));
    const [, init] = fetchMock.mock.calls.find(([u, i]) => u === "/api/questions" && i?.method === "POST")!;
    expect(JSON.parse(String(init!.body))).toEqual({
      project_key: "PAY", body: "How are webhooks signed?", context: "", task_key: "WEB-4",
    });
  });

  it("shows the open-question cap as a clear error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url === "/api/questions/targets"
          ? json([{ key: "PAY", name: "Payments" }])
          : url === "/api/questions/suggest"
            ? json([])
            : json({ detail: "too_many_open_questions" }, 429),
      ),
    );
    wrap(<AskQuestion />);
    await screen.findByRole("option", { name: "PAY — Payments" });
    fireEvent.change(screen.getByLabelText("Project"), { target: { value: "PAY" } });
    fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Anything?" } });
    fireEvent.click(screen.getByRole("button", { name: "Check for existing answers" }));
    expect(await screen.findByText("No existing answers found.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Ask anyway" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("You have 20 open questions");
  });

  describe("send shortcut", () => {
    function setup(suggest: () => Promise<Response> = async () => json([])) {
      const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/questions/targets") return json([{ key: "PAY", name: "Payments" }]);
        if (url === "/api/questions/suggest") return suggest();
        if (url === "/api/questions" && init?.method === "POST") return json({ question: Q, suggestions: [] }, 201);
        return json([]);
      });
      vi.stubGlobal("fetch", fetchMock);
      wrap(<AskQuestion />);
      return fetchMock;
    }
    const posts = (fetchMock: ReturnType<typeof setup>, url: string) =>
      fetchMock.mock.calls.filter(([u, i]) => u === url && i?.method === "POST");

    async function fill() {
      await screen.findByRole("option", { name: "PAY — Payments" });
      fireEvent.change(screen.getByLabelText("Project"), { target: { value: "PAY" } });
      fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Signed how?" } });
    }

    it("Check for existing answers shows the keycap", () => {
      setup();
      expect(screen.getByRole("button", { name: "Check for existing answers" }).querySelector("kbd")).toHaveTextContent("Ctrl ↵");
    });

    it.each(["Question", "Context (optional)"])("Ctrl+Enter checks, then ⌘+Enter in %s asks", async (field) => {
      const fetchMock = setup();
      await fill();
      fireEvent.keyDown(screen.getByLabelText("Question"), { key: "Enter", ctrlKey: true });
      const askAnyway = await screen.findByRole("button", { name: "Ask anyway" });
      expect(posts(fetchMock, "/api/questions/suggest")).toHaveLength(1);
      expect(askAnyway.querySelector("kbd")).toHaveTextContent("Ctrl ↵");
      expect(posts(fetchMock, "/api/questions")).toHaveLength(0);
      fireEvent.keyDown(screen.getByLabelText(field), { key: "Enter", metaKey: true });
      await waitFor(() => expect(posts(fetchMock, "/api/questions")).toHaveLength(1));
      expect(posts(fetchMock, "/api/questions/suggest")).toHaveLength(1);
    });

    it("plain Enter posts nothing", async () => {
      const fetchMock = setup();
      await fill();
      fireEvent.keyDown(screen.getByLabelText("Question"), { key: "Enter" });
      await new Promise((r) => setTimeout(r, 50));
      expect(posts(fetchMock, "/api/questions/suggest")).toHaveLength(0);
    });

    it("two quick presses while checking check once", async () => {
      const fetchMock = setup(() => new Promise<Response>(() => {}));
      await fill();
      fireEvent.keyDown(screen.getByLabelText("Question"), { key: "Enter", ctrlKey: true });
      fireEvent.keyDown(screen.getByLabelText("Question"), { key: "Enter", ctrlKey: true });
      await new Promise((r) => setTimeout(r, 50));
      expect(posts(fetchMock, "/api/questions/suggest")).toHaveLength(1);
    });
  });
});

describe("AskQuestion: who answers", () => {
  const AGENTS = [
    { id: "a1", name: "Mona's Claude Code", program: "claude_code", state: "free" },
    { id: "a2", name: "Sam's Claude Code", program: "claude_code", state: "busy" },
    { id: "a3", name: "Mona's Codex", program: "codex", state: "free" },
    { id: "a4", name: "Lee's Codex", program: "codex", state: "offline" },
  ];

  function setup() {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/questions/targets") return json([{ key: "PAY", name: "Payments" }]);
      if (url === "/api/questions/targets/PAY/agents") return json(AGENTS);
      if (url === "/api/questions/suggest") return json([]);
      if (url === "/api/questions" && init?.method === "POST") return json({ question: Q, suggestions: [] }, 201);
      return json([]);
    });
    vi.stubGlobal("fetch", fetchMock);
    wrap(<AskQuestion />);
    return fetchMock;
  }

  async function ask(fetchMock: ReturnType<typeof setup>) {
    fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Signed how?" } });
    fireEvent.click(screen.getByRole("button", { name: "Check for existing answers" }));
    fireEvent.click(await screen.findByRole("button", { name: "Ask anyway" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u, i]) => u === "/api/questions" && i?.method === "POST")).toBe(true));
    const [, init] = fetchMock.mock.calls.find(([u, i]) => u === "/api/questions" && i?.method === "POST")!;
    return JSON.parse(String(init!.body));
  }

  it("lists any free agent, each program, and each agent with whether it's free", async () => {
    setup();
    await screen.findByRole("option", { name: "PAY — Payments" });
    fireEvent.change(screen.getByLabelText("Project"), { target: { value: "PAY" } });
    await screen.findByRole("option", { name: /Mona's Codex/ });
    const options = [...(screen.getByLabelText("Answered by") as HTMLSelectElement).options].map((o) => o.textContent);
    expect(options).toEqual([
      "Any free agent",
      "Any Claude Code agent",
      "Any Codex agent",
      "Any OMP agent",
      "Mona's Claude Code · free",
      "Sam's Claude Code · busy",
      "Mona's Codex · free",
      "Lee's Codex · offline",
    ]);
    expect(screen.queryByRole("radio", { name: /Wait for them/ })).toBeNull(); // any free agent: no second choice
  });

  it("asks for a program's agents, waiting for them by default", async () => {
    const fetchMock = setup();
    await screen.findByRole("option", { name: "PAY — Payments" });
    fireEvent.change(screen.getByLabelText("Project"), { target: { value: "PAY" } });
    await screen.findByRole("option", { name: /Mona's Codex/ });
    fireEvent.change(screen.getByLabelText("Answered by"), { target: { value: "program:claude_code" } });
    expect(screen.getByText("2 of PAY's agents · 1 free now")).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Wait for them/ })).toBeChecked();
    expect(await ask(fetchMock)).toMatchObject({ prefer_program: "claude_code", if_busy: "wait" });
  });

  it("asks one agent, letting another answer when it's busy", async () => {
    const fetchMock = setup();
    await screen.findByRole("option", { name: "PAY — Payments" });
    fireEvent.change(screen.getByLabelText("Project"), { target: { value: "PAY" } });
    await screen.findByRole("option", { name: /Sam's Claude Code/ });
    fireEvent.change(screen.getByLabelText("Answered by"), { target: { value: "agent:a2" } });
    fireEvent.click(screen.getByRole("radio", { name: /Let another agent answer/ }));
    expect(await ask(fetchMock)).toMatchObject({ prefer_agent_id: "a2", if_busy: "another" });
  });
});

describe("QuestionView", () => {
  it("marks a question asked from an IDE", () => {
    wrap(<QuestionView question={{ ...Q, source: "ide" }} />);
    expect(screen.getByText("asked by Ann", { exact: false }).nextSibling).toHaveTextContent("from their IDE");
    cleanup();
    wrap(<QuestionView question={{ ...Q, source: "web" }} />);
    expect(screen.queryByText("from their IDE")).toBeNull();
  });

  it("shows who the asker wanted to answer", () => {
    wrap(<QuestionView question={{ ...Q, preference: { program: "claude_code", agent: null, if_busy: "wait" } }} />);
    expect(screen.getByText("For: Claude Code agents · waits if busy")).toBeInTheDocument();
    cleanup();
    wrap(<QuestionView question={{ ...Q, preference: { program: null, agent: { id: "a1", name: "Mona's Codex" }, if_busy: "another" } }} />);
    expect(screen.getByText("For: Mona's Codex · another agent if busy")).toBeInTheDocument();
  });

  it("status lines for every status", () => {
    const cases: [Partial<Question>, string][] = [
      [{ status: "queued" }, "Waiting for a runner of PAY"],
      [{ status: "routed", answering: AGENT }, "Being answered by Bob's Claude"],
      [{ status: "draft", answering: AGENT }, "Draft awaiting Bob's approval"],
      [{ status: "needs_human" }, "Needs a human answer"],
      [{ status: "answered", answer_md: "x", answered_by: { user: { id: "u3", name: "Cy" }, agent: null } }, "Answered by Cy"],
      [{ status: "answered", answer_md: "x", answered_by: AGENT }, "Answered by Bob's Claude (Bob)"],
      [{ status: "withdrawn" }, "Withdrawn"],
    ];
    for (const [patch, line] of cases) {
      wrap(<QuestionView question={{ ...Q, ...patch }} />);
      expect(screen.getByText(line)).toBeInTheDocument();
      cleanup();
    }
  });

  it("renders answer markdown, citations and redacted notice", () => {
    wrap(
      <QuestionView
        question={{
          ...Q,
          status: "answered",
          answer_md: "Signed with **HMAC** in `sign.py`.",
          citations: [{ path: "app/sign.py", start_line: 3, end_line: 9 }],
          redacted: true,
          kb_document_id: "d9",
          kb_document_readable: true,
          answered_by: AGENT,
        }}
      />,
    );
    expect(screen.getByText("HMAC").tagName).toBe("STRONG");
    expect(screen.getByText("app/sign.py:3-9")).toHaveClass("font-mono");
    expect(screen.getByText("Secrets were removed from this answer.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "View in Knowledge Base" })).toHaveAttribute("href", "/kb/doc/d9");
  });

  it("question text renders without raw html", () => {
    const { container } = wrap(
      <QuestionView
        question={{
          ...Q,
          status: "answered",
          body: "<img src=x onerror=alert(1)> body",
          answer_md: "<script>alert(1)</script><b>bold?</b>",
          answered_by: AGENT,
        }}
      />,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    expect(screen.getByText(/<img src=x onerror=alert\(1\)> body/)).toBeInTheDocument();
  });

  it("withdraw shows only when allowed", async () => {
    const fetchMock = vi.fn(async () => json({ ...Q, status: "withdrawn" }));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<QuestionView question={Q} />);
    expect(screen.queryByRole("button", { name: "Withdraw" })).toBeNull();
    cleanup();
    wrap(<QuestionView question={{ ...Q, can_withdraw: true }} />);
    fireEvent.click(screen.getByRole("button", { name: "Withdraw" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/questions/q1/withdraw", expect.anything()));
  });

  it("with a person: says why, and offers Try again and Ask a specific agent before the Answer form", () => {
    const reason = { code: "all_tried", text: "Every agent of PAY has tried: pay-claude gave no answer.", short: "pay-claude gave no answer" };
    wrap(
      <QuestionView
        question={{ ...Q, status: "needs_human", human_reason: reason, can_retry: true, can_assign: true, can_answer: true }}
      />,
    );
    const badge = screen.getByText("Needs a human answer");
    const why = screen.getByText(reason.text);
    expect(badge.compareDocumentPosition(why) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const retry = screen.getByRole("button", { name: "Try again" });
    const pick = screen.getByRole("combobox", { name: "Ask a specific agent" });
    const answer = screen.getByText("Answer it yourself");
    expect(retry.compareDocumentPosition(answer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(pick.compareDocumentPosition(answer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("re-sent to one agent: waits for it and says who asked", () => {
    wrap(
      <QuestionView
        question={{
          ...Q,
          status: "queued",
          preference: { program: null, agent: { id: "a7", name: "slw-omp" }, if_busy: "wait" },
          resent_by: { id: "u1", name: "Ann" },
          can_assign: true,
        }}
      />,
    );
    expect(screen.getByText("Waiting for slw-omp")).toBeInTheDocument();
    expect(screen.getByText("Ann asked slw-omp to answer it. It waits until slw-omp is free.")).toBeInTheDocument();
  });

  it("no re-send actions without the right, and no reason once answered", () => {
    const reason = { code: "tries_used", text: "3 tries used.", short: "3 tries used" };
    wrap(<QuestionView question={{ ...Q, status: "needs_human", human_reason: reason }} />);
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(screen.queryByRole("combobox", { name: "Ask a specific agent" })).toBeNull();
    cleanup();
    wrap(<QuestionView question={{ ...Q, status: "answered", answer_md: "x", answered_by: AGENT }} />);
    expect(screen.queryByText("3 tries used.")).toBeNull();
    expect(screen.queryByText(/asked .* to answer it/)).toBeNull();
  });
});

describe("DraftReview", () => {
  const draftQ: Question = {
    ...Q,
    status: "draft",
    can_approve: true,
    answering: AGENT,
    draft: { answer_md: "Draft text", citations: [{ path: "a.py", start_line: 1, end_line: 2 }], agent: AGENT.agent },
  };

  it("approve sends edit and reject requires reason", async () => {
    const fetchMock = vi.fn(async () => json({ ...draftQ, status: "answered" }));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<DraftReview question={draftQ} />);
    fireEvent.change(screen.getByLabelText("Draft answer text"), { target: { value: "Edited text" } });
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/questions/q1/approve");
    expect(JSON.parse(String(init.body))).toEqual({ answer_md: "Edited text" });

    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    const submit = screen.getByRole("button", { name: "Reject draft" });
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Why is it wrong/), { target: { value: "Stale file" } });
    fireEvent.click(submit);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    const [rurl, rinit] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(rurl).toBe("/api/questions/q1/reject");
    expect(JSON.parse(String(rinit.body))).toEqual({ reason: "Stale file" });
  });

  it("approve without an edit sends no text, and nothing shows without can_approve", async () => {
    const fetchMock = vi.fn(async () => json(draftQ));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<DraftReview question={draftQ} />);
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(JSON.parse(String((fetchMock.mock.calls[0] as unknown as [string, RequestInit])[1].body))).toEqual({});
    cleanup();
    wrap(<DraftReview question={{ ...draftQ, can_approve: false }} />);
    expect(screen.queryByRole("region", { name: "Draft answer" })).toBeNull();
  });
});

describe("AnswerForm", () => {
  it("only when can_answer", async () => {
    wrap(<AnswerForm question={Q} />);
    expect(screen.queryByRole("form", { name: "Answer" })).toBeNull();
    cleanup();
    const fetchMock = vi.fn(async () => json({ ...Q, status: "answered" }));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<AnswerForm question={{ ...Q, status: "routed", can_answer: true }} />);
    expect(screen.getByText("Answering now stops the agent that is working on it.")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Answer it yourself"), { target: { value: "HMAC." } });
    fireEvent.click(screen.getByRole("button", { name: "Post answer" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/questions/q1/answer");
    expect(JSON.parse(String(init.body))).toEqual({ answer_md: "HMAC." });
  });

  const answerable = { ...Q, can_answer: true };
  const answerPosts = (fetchMock: ReturnType<typeof vi.fn>) =>
    fetchMock.mock.calls.filter(([u, i]) => u === "/api/questions/q1/answer" && (i as RequestInit)?.method === "POST");

  it("Post answer shows the keycap", () => {
    wrap(<AnswerForm question={answerable} />);
    expect(screen.getByRole("button", { name: "Post answer" }).querySelector("kbd")).toHaveTextContent("Ctrl ↵");
  });

  it.each([
    ["Ctrl", { ctrlKey: true }],
    ["⌘", { metaKey: true }],
  ])("%s+Enter posts the answer once", async (_, mod) => {
    const fetchMock = vi.fn(async () => json({ ...Q, status: "answered" }));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<AnswerForm question={answerable} />);
    const box = screen.getByLabelText("Answer it yourself");
    fireEvent.change(box, { target: { value: "HMAC." } });
    fireEvent.keyDown(box, { key: "Enter", ...mod });
    await waitFor(() => expect(answerPosts(fetchMock)).toHaveLength(1));
    expect(JSON.parse(String((answerPosts(fetchMock)[0][1] as RequestInit).body))).toEqual({ answer_md: "HMAC." });
  });

  it("plain Enter, or Ctrl+Enter on an empty box, posts nothing", async () => {
    const fetchMock = vi.fn(async () => json({ ...Q, status: "answered" }));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<AnswerForm question={answerable} />);
    const box = screen.getByLabelText("Answer it yourself");
    fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
    fireEvent.change(box, { target: { value: "HMAC." } });
    fireEvent.keyDown(box, { key: "Enter" });
    await new Promise((r) => setTimeout(r, 50));
    expect(answerPosts(fetchMock)).toHaveLength(0);
  });

  it("Ctrl+Enter twice while posting posts once", async () => {
    const fetchMock = vi.fn(() => new Promise<Response>(() => {}));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<AnswerForm question={answerable} />);
    const box = screen.getByLabelText("Answer it yourself");
    fireEvent.change(box, { target: { value: "HMAC." } });
    fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
    fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
    await new Promise((r) => setTimeout(r, 50));
    expect(answerPosts(fetchMock)).toHaveLength(1);
  });
});

describe("TaskQuestions", () => {
  it("TaskQuestions and waiting badge", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json([{ ...Q, status: "routed", answering: AGENT }])));
    wrap(<TaskQuestions taskKey="WEB-4" />);
    expect(await screen.findByRole("link", { name: "How are webhooks signed?" })).toHaveAttribute("href", "/questions/q1");
    expect(screen.getByText("Being answered by Bob's Claude")).toBeInTheDocument();
    cleanup();
    wrap(<WaitingBadge projects={["PAY", "OPS"]} />);
    expect(screen.getByText("Waiting on PAY, OPS")).toBeInTheDocument();
    cleanup();
    const { container } = wrap(<WaitingBadge projects={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("puts each follow-up under the question it follows", async () => {
    const first = { ...Q, id: "q3", ref: "ANS-Q3", title: "Which header carries the signature?" };
    const other = { ...Q, id: "q7", ref: "PAY-Q7", title: "What does the refund webhook send?" };
    const later = { ...Q, id: "q4", ref: "ANS-Q4", title: "Seconds or ms?", follow_up_of: { id: "q3", ref: "ANS-Q3" } };
    vi.stubGlobal("fetch", vi.fn(async () => json([first, other, later])));
    wrap(<TaskQuestions taskKey="WEB-4" />);
    await screen.findByRole("link", { name: "Seconds or ms?" });
    const rows = within(screen.getByRole("list", { name: "Questions to other projects" })).getAllByRole("listitem");
    expect(rows.map((r) => r.textContent?.slice(0, 6))).toEqual(["ANS-Q3", "ANS-Q4", "PAY-Q7"]);
    expect(rows[1]).toHaveAttribute("data-follow-up");
    expect(rows[0]).not.toHaveAttribute("data-follow-up");
  });

  it("asks another project from the task", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/questions/targets") return json([{ key: "PAY", name: "Payments" }]);
      if (url === "/api/questions/suggest") return json([]);
      if (url === "/api/questions" && init?.method === "POST") return json({ question: Q, suggestions: [] }, 201);
      return json([]);
    });
    vi.stubGlobal("fetch", fetchMock);
    wrap(<TaskQuestions taskKey="WEB-4" />);
    fireEvent.click(await screen.findByRole("button", { name: "Ask another project" }));
    await screen.findByRole("option", { name: "PAY — Payments" });
    fireEvent.change(screen.getByLabelText("Project"), { target: { value: "PAY" } });
    fireEvent.change(screen.getByLabelText("Question"), { target: { value: "Which port?" } });
    fireEvent.click(screen.getByRole("button", { name: "Check for existing answers" }));
    fireEvent.click(await screen.findByRole("button", { name: "Ask anyway" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Ask a project" })).toBeNull());
    const [, init] = fetchMock.mock.calls.find(([u, i]) => u === "/api/questions" && i?.method === "POST")!;
    expect(JSON.parse(String(init!.body)).task_key).toBe("WEB-4");
  });

  it("question events refresh questions and tasks", () => {
    expect(invalidationsFor({ type: "question.updated", user_id: "u1" }, new Map())).toEqual([["questions"], ["task"]]);
  });

  it("task questions refresh on task events", () => {
    const keys = invalidationsFor({ type: "task.updated", project_id: "p1", task_id: "t1" }, new Map([["p1", "WEB"]]));
    expect(keys).toContainEqual(["questions", "task"]);
  });

  it("Ask hidden for viewers and without task write", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => (url === "/api/auth/me" ? json({ user: { id: "u9", name: "Vi", role: "viewer" } }) : json([]))));
    wrap(<TaskQuestions taskKey="WEB-4" canAsk={false} />);
    await screen.findByText("Questions to other projects");
    expect(screen.queryByRole("button", { name: "Ask another project" })).toBeNull();
    cleanup();
    wrap(<QuestionsPage />);
    await waitFor(() => expect(screen.queryByRole("tab", { name: "Ask" })).toBeNull());
    expect(screen.getByRole("tab", { name: "My questions" })).toHaveAttribute("aria-selected", "true");
  });
});

describe("Knowledge Base link", () => {
  it("View in Knowledge Base only when readable", () => {
    const answered = { ...Q, status: "answered", answer_md: "HMAC.", kb_document_id: "d1" } as Question;
    wrap(<QuestionView question={{ ...answered, kb_document_readable: false }} />);
    expect(screen.queryByRole("link", { name: "View in Knowledge Base" })).toBeNull();
    cleanup();
    wrap(<QuestionView question={{ ...answered, kb_document_readable: true }} />);
    expect(screen.getByRole("link", { name: "View in Knowledge Base" })).toHaveAttribute("href", "/kb/doc/d1");
  });
});
