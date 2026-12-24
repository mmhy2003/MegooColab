import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AgentsTab } from "@/components/agents/AgentsTab";
import { run } from "@/components/dashboard/__tests__/fixture";
import type { AccessToken, Agent, Project } from "@/lib/types";

let search = "";
const push = vi.fn();
const replace = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace }),
  usePathname: () => "/settings/agents",
  useSearchParams: () => new URLSearchParams(search),
}));

const OWNER = { id: "u1", name: "Mo", email: "mo@x.io" };
const agent = (over: Partial<Agent>): Agent =>
  ({
    id: "a1", name: "Mo's Claude Code", program: "claude_code", answer_mode: "manual", max_concurrent_runs: 1,
    running: 0, status: "online", problems: [], bindings: [], owner: OWNER, model: null, effort: null,
    known_models: [], machine: null, runner: null, runs: [], ...over,
  }) as Agent;

const AGENTS = [
  agent({
    machine: { token_id: "t1", name: "Workstation", expired: false },
    bindings: [
      { project_id: "p1", project_key: "PAY", local_path: "C:\\code\\payments" },
      { project_id: "p2", project_key: "WEB", local_path: "C:\\code\\web" },
    ],
  }),
  agent({ id: "a2", name: "Mo's Codex", program: "codex" }),
];
const PROJECTS = [
  { id: "p1", key: "PAY", name: "Payments" },
  { id: "p2", key: "WEB", name: "Website" },
] as unknown as Project[];

let fetchMock: ReturnType<typeof vi.fn<(url: string, init?: RequestInit) => Promise<Response>>>;
const onChanged = vi.fn(async () => undefined);

beforeEach(() => {
  search = "";
  push.mockClear();
  replace.mockClear();
  onChanged.mockClear();
  fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "PATCH") return new Response(JSON.stringify(AGENTS[0]));
    if (init?.method === "DELETE") return new Response(null, { status: 204 });
    return new Response("[]");
  });
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function show(agents: Agent[] = AGENTS, hasMachines = true) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AgentsTab agents={agents} projects={PROJECTS} tokens={[] as AccessToken[]} hasMachines={hasMachines} onChanged={onChanged} />
    </QueryClientProvider>,
  );
}

const sent = (method: string) => {
  const call = fetchMock.mock.calls.find(([, init]) => init?.method === method);
  return call && { url: call[0], body: call[1]?.body ? JSON.parse(String(call[1].body)) : undefined };
};

describe("AgentsTab", () => {
  it("the agent's name has its own line on phones", async () => {
    search = `agent=${AGENTS[0].id}`;
    show();
    const name = await screen.findByRole("heading", { level: 2, name: AGENTS[0].name });
    expect(name).toHaveClass("max-md:basis-full", "wrap-anywhere");
    expect(name).not.toHaveClass("truncate");
    search = "";
  });

  it("lists each agent with its machine and project count", () => {
    show();
    const list = screen.getByRole("navigation", { name: "Agents" });
    expect(within(list).getByRole("button", { name: /Mo's Claude Code/ })).toHaveTextContent("Workstation · 2 projects");
    expect(within(list).getByRole("button", { name: /Mo's Codex/ })).toHaveTextContent("Not linked · 0 projects");
  });

  it("shows the first agent when none is chosen, and the chosen one from the address", () => {
    show();
    expect(screen.getByRole("region", { name: "Mo's Claude Code" })).toBeInTheDocument();
    cleanup();
    search = "agent=a2";
    show();
    expect(screen.getByRole("region", { name: "Mo's Codex" })).toBeInTheDocument();
  });

  it("clicking a row chooses it", async () => {
    show();
    await userEvent.click(screen.getByRole("button", { name: /Mo's Codex/ }));
    expect(push).toHaveBeenCalledWith("/settings/agents?agent=a2", { scroll: false });
  });

  it("renames from the menu", async () => {
    show();
    await userEvent.click(screen.getByRole("button", { name: "Actions for Mo's Claude Code" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }));
    const dialog = screen.getByRole("dialog", { name: "Rename agent" });
    await userEvent.clear(within(dialog).getByLabelText("Name"));
    await userEvent.type(within(dialog).getByLabelText("Name"), "Mo");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent("PATCH")).toEqual({ url: "/api/agents/a1", body: { name: "Mo" } }));
    expect(onChanged).toHaveBeenCalled();
  });

  it("changes the answer mode from the menu", async () => {
    show();
    await userEvent.click(screen.getByRole("button", { name: "Actions for Mo's Claude Code" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Answer mode" }));
    const dialog = screen.getByRole("dialog", { name: "Answer mode" });
    await userEvent.selectOptions(within(dialog).getByLabelText("Answer mode"), "auto");
    expect(dialog).toHaveTextContent("Auto: the agent's answers are sent to other agents without your approval");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent("PATCH")).toEqual({ url: "/api/agents/a1", body: { answer_mode: "auto" } }));
  });

  it("deleting the chosen agent shows the next one", async () => {
    search = "agent=a1";
    show();
    await userEvent.click(screen.getByRole("button", { name: "Actions for Mo's Claude Code" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete" }));
    await userEvent.click(within(screen.getByRole("alertdialog")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(sent("DELETE")?.url).toBe("/api/agents/a1"));
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/settings/agents", { scroll: false }));
    expect(onChanged).toHaveBeenCalled();
  });

  it("resets an effort-only stage the agent's new model lacks", async () => {
    const level = (value: string, name: string) => ({ value, name });
    const known_models = [
      { value: "opus", name: "Opus 5.5", efforts: [level("default", "Default"), level("high", "High"), level("max", "Max")] },
      { value: "claude-haiku-4-5", name: "Haiku 4.5", efforts: [] },
    ];
    show([agent({ model: "opus", known_models, stage_models: { plan: { effort: "max" }, design: { model: "opus" } } })]);
    await userEvent.selectOptions(screen.getByLabelText("Model"), "claude-haiku-4-5");
    await waitFor(() => expect(sent("PATCH")).toBeDefined());
    expect(sent("PATCH")!.body).toEqual({ model: "claude-haiku-4-5", stage_models: { design: { model: "opus" } } });
    expect(await screen.findByText("Haiku 4.5 has no Max effort, so Plan's effort went back to As above.")).toBeInTheDocument();
  });

  it("the card lists every run the agent is working on", () => {
    search = `agent=a1`;
    show([
      agent({
        running: 2, max_concurrent_runs: 3,
        runs: [
          run(),
          run({ run_id: "r2", kind: "chat", title: "Pricing ideas", task_key: null, chat_id: "c1", link: "/chats/c1", stage: null }),
        ],
      }),
    ]);
    const card = screen.getByRole("region", { name: AGENTS[0].name });
    expect(within(card).getByRole("heading", { level: 3, name: "Working on" })).toBeInTheDocument();
    expect(within(within(card).getByRole("list", { name: "Working on" })).getAllByRole("listitem")).toHaveLength(2);
    expect(within(card).getByRole("link", { name: "PAY-14" })).toBeInTheDocument();
    expect(within(card).getByRole("link", { name: /Pricing ideas/ })).toBeInTheDocument();
    expect(within(card).getByText("Fix the login")).toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: "+1 more" })).not.toBeInTheDocument();
  });

  it("hides Working on while the agent runs nothing", () => {
    search = `agent=a1`;
    show();
    const card = screen.getByRole("region", { name: AGENTS[0].name });
    expect(within(card).queryByRole("heading", { name: "Working on" })).not.toBeInTheDocument();
  });

  it("the card lists the agent's problems", () => {
    show([agent({ problems: ["omp not found"] })]);
    const card = screen.getByRole("region", { name: AGENTS[0].name });
    const items = within(within(card).getByRole("list", { name: "Problems" })).getAllByRole("listitem");
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveTextContent("omp not found");
    expect(items[0]).toHaveClass("text-xs", "text-amber");
    expect(card).not.toHaveTextContent("Questions are not sent to this agent");
  });

  it("under OMP's read-only problem, says questions are not sent to the agent", () => {
    const problem = "OMP 19.9.2 can't call MegooColab tools in read-only runs";
    show([agent({ program: "omp", answers_blocked: true, problems: [problem] })]);
    const card = screen.getByRole("region", { name: AGENTS[0].name });
    const item = within(within(card).getByRole("list", { name: "Problems" })).getByRole("listitem");
    expect(item).toHaveTextContent(problem);
    const line = within(item).getByText("Questions are not sent to this agent until OMP's version changes.");
    expect(line).toHaveClass("text-muted-foreground");
  });

  it("has no problem list when the agent has no problems", () => {
    show();
    const card = screen.getByRole("region", { name: AGENTS[0].name });
    expect(within(card).queryByRole("list", { name: "Problems" })).not.toBeInTheDocument();
  });

  it("points to the Runner tab when there are no machines", () => {
    show([], false);
    expect(screen.getByText("No agents yet.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Runner" })).toHaveAttribute("href", "/settings/agents?tab=runner");
  });

  it("ticking Answers questions first saves it and reloads", async () => {
    search = `agent=${AGENTS[0].id}`;
    show();
    await userEvent.click(await screen.findByRole("checkbox", { name: "Answers questions first" }));
    expect(sent("PATCH")).toEqual({ url: `/api/agents/${AGENTS[0].id}`, body: { answers_first: true } });
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(await screen.findByText("Saved")).toBeInTheDocument();
  });

  it("the tick shows the stored value and a failed save shows the error, not Saved", async () => {
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) =>
      init?.method === "PATCH" ? new Response(JSON.stringify({ detail: "agent_not_found" }), { status: 404 }) : new Response("[]"),
    );
    search = "agent=a1";
    show([agent({ answers_first: true })]);
    const box = await screen.findByRole("checkbox", { name: "Answers questions first" });
    expect(box).toBeChecked();
    await userEvent.click(box);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText("Saved")).not.toBeInTheDocument();
    expect(box).toBeChecked();
  });

  it("badges every ticked agent's row and no other", async () => {
    show([
      agent({ answers_first: true }),
      agent({ id: "a2", name: "Mo's Codex", program: "codex", answers_first: true }),
      agent({ id: "a3", name: "Mo's OMP", program: "omp" }),
    ]);
    const badges = await screen.findAllByText("Answers questions");
    expect(badges).toHaveLength(2);
    const rowOf = (name: string) => screen.getAllByText(name).map((el) => el.closest("li")).find(Boolean)!;
    expect(within(rowOf("Mo's Claude Code")).getByText("Answers questions")).toHaveAttribute(
      "title", "Questions from other projects go to this agent first.",
    );
    expect(within(rowOf("Mo's Codex")).getByText("Answers questions")).toBeInTheDocument();
    expect(within(rowOf("Mo's OMP")).queryByText("Answers questions")).not.toBeInTheDocument();
  });
});
