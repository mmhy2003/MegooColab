import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace: vi.fn() }),
  usePathname: () => "/chats/c1",
  useSearchParams: () => new URLSearchParams(),
}));

import { RoundSections } from "@/components/chats/RoundSections";
import { chat } from "@/components/chats/__tests__/fixtures";

const TASK = { id: "t7", key: "PAY-7", title: "Fix empty email", type: "task", subtask_count: 2, subtask_done_count: 1 };
const SUBTASKS = [
  { id: "s1", key: "PAY-8", title: "Validate the email", type: "subtask", parent_id: "t7", column_category: "done" },
  { id: "s2", key: "PAY-9", title: "Show the error", type: "subtask", parent_id: "t7", column_category: "todo" },
];
const DESIGN = { kind: "design", status: "awaiting_approval", version: 1 };

/** The round's task with what it holds; empty means a round with nothing but its conversation. */
function show({ latest, empty = false, activity = [], mode, mockups = [] }: {
  latest: boolean; empty?: boolean; activity?: unknown[]; mode?: "workflow" | "freestyle"; mockups?: unknown[];
}) {
  const fetched = vi.fn(async (url: string) => {
    const body =
      url === "/api/tasks/PAY-7" ? { ...TASK, ...(empty ? { subtask_count: 0, subtask_done_count: 0 } : {}) }
      : url.startsWith("/api/projects/PAY/tasks") ? (empty ? [] : SUBTASKS)
      : url === "/api/tasks/PAY-7/workflow" ? { documents: empty ? [] : [DESIGN], can_act: true }
      : url === "/api/tasks/PAY-7/records" ? { decisions: [] }
      : url.startsWith("/api/tasks/PAY-7/activity") ? activity
      : url === "/api/tasks/PAY-7/mockups" ? mockups
      : url === "/api/tasks/PAY-7/attachments" ? (empty ? [] : [{ id: "a1", task_id: "t7", filename: "notes.txt", content_type: "text/plain", size: 4, uploaded_by: null, created_at: "2026-11-01T10:00:00Z", image: false, message_kind: null, message_id: null }])
      : [];
    return new Response(JSON.stringify(body), { status: 200 });
  });
  vi.stubGlobal("fetch", fetched);
  const c = chat(mode ? { mode } : {});
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <RoundSections chat={c} round={c.rounds[0]} latest={latest} />
    </QueryClientProvider>,
  );
  return fetched;
}

const shown = (v: number) => ({ id: `m${v}`, version: v, title: `Layout ${v}`, choices: [], created_at: "2026-11-20T10:00:00Z", from_question: false });
const asked = (v: number) => ({ ...shown(v), choices: ["a"], from_question: true });
const row = (v: number) => ({ type: "event", id: `e${v}`, at: `2026-11-20T10:0${v}:00Z`, actor: null, kind: "mockup.shown",
  data: { version: v, title: `Layout ${v}` } });

const headings = () =>screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("RoundSections", () => {
  it("shows a round as a task shows itself: its parts in the task's order, the conversation last", async () => {
    show({ latest: true });
    expect(await screen.findByText("Validate the email")).toBeInTheDocument();
    await screen.findByText("notes.txt");
    expect(headings()).toEqual(["Subtasks (1/2)", "Design", "Questions to other projects", "Attachments", "Activity"]);
  });

  it("the latest round shows every part, even an empty one", async () => {
    show({ latest: true, empty: true });
    await screen.findByText("Subtasks (0/0)");
    expect(headings()).toEqual(["Subtasks (0/0)", "Questions to other projects", "Attachments", "Activity"]);
  });

  it("each part is a region named by its heading", async () => {
    show({ latest: true });
    expect(await screen.findByRole("region", { name: "Design" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Activity" })).toBeInTheDocument();
  });

  it("an earlier round shows only the parts with something in them", async () => {
    show({ latest: false, empty: true });
    await screen.findByRole("heading", { level: 3, name: "Activity" });
    expect(headings()).toEqual(["Activity"]);
  });

  it("a subtask opens its own page; the agent's plan makes them, so none is added here", async () => {
    show({ latest: true });
    await userEvent.click(await screen.findByRole("button", { name: /Validate the email/ }));
    expect(push).toHaveBeenCalledWith("/projects/PAY/tasks/8");
    expect(screen.queryByLabelText("New subtask")).toBeNull();
  });

  it("a round whose activity has a card shows its title", async () => {
    const surface = { version: "1.0", createSurface: { surfaceId: "card-0123456789ab", catalogId: "urn:megoocolab:a2ui:catalog:v1",
      components: [{ id: "root", component: "StatTile", label: "Passed", value: "412" }] } };
    show({ latest: false, empty: true, activity: [{ type: "card", id: "k1", at: "2026-11-20T10:01:00Z", actor: null,
      card: { id: "k1", title: "Test results", text: "412 passed.", surface, agent: { id: "a1", name: "laptop-claude" } } }] });
    expect(await screen.findByRole("heading", { name: "Test results" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Activity" })).toHaveTextContent("laptop-claude showed a card");
  });

  it("a freestyle chat draws its mockup panel in the thread, on the newest shown mockup", async () => {
    show({ latest: true, empty: true, mode: "freestyle", mockups: [shown(1), shown(2), asked(3)], activity: [row(1), row(2)] });
    const thread = await screen.findByRole("region", { name: "Activity" });
    const versions = await within(thread).findByRole("group", { name: "Mockup versions" });
    expect(within(versions).getByRole("button", { name: "v2" })).toHaveAttribute("aria-pressed", "true");
    expect(within(thread).getByText("v2 of 3")).toBeInTheDocument();
    expect(headings()).not.toContain("Mockups");
    await userEvent.click(within(thread).getByRole("button", { name: "View mockup v1" }));
    expect(within(versions).getByRole("button", { name: "v1" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("textbox", { name: "Feedback" })).toBeNull();
  });

  it("a workflow chat keeps the Mockups section", async () => {
    show({ latest: true, empty: true, mode: "workflow", mockups: [shown(1), shown(2), asked(3)], activity: [row(1), row(2)] });
    expect(await screen.findByRole("heading", { level: 3, name: "Mockups" })).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Activity" })).queryByRole("group", { name: "Mockup versions" })).toBeNull();
  });

  it("a freestyle chat whose newest shown mockup isn't loaded falls back to the top section, without Feedback", async () => {
    show({ latest: true, empty: true, mode: "freestyle", mockups: [shown(1)], activity: [] });
    expect(await screen.findByRole("heading", { level: 3, name: "Mockups" })).toBeInTheDocument();
    await screen.findByRole("group", { name: "Mockup versions" });
    expect(screen.queryByRole("textbox", { name: "Feedback" })).toBeNull();
  });

  it("a freestyle chat with only question mockups draws no panel", async () => {
    const fetched = show({ latest: true, empty: true, mode: "freestyle", mockups: [asked(1)], activity: [] });
    await screen.findByRole("heading", { level: 3, name: "Activity" });
    // let the mockups list arrive, so the absence below isn't only that it is still loading
    await waitFor(() => expect(fetched).toHaveBeenCalledWith("/api/tasks/PAY-7/mockups", expect.anything()));
    await act(() => new Promise((r) => setTimeout(r, 20)));
    expect(screen.queryByRole("heading", { level: 3, name: "Mockups" })).toBeNull();
    expect(screen.queryByRole("group", { name: "Mockup versions" })).toBeNull();
  });
});
