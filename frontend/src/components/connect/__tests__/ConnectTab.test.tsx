import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ConnectTab } from "@/components/connect/ConnectTab";

const SECRET = "mgc_fresh_secret";
const CREATED = {
  token: {
    id: "t-new", name: "My IDE", prefix: "mgc_fres", scopes: ["mcp_read"], agents: [], expires_at: null,
    last_used_at: null, created_at: "2026-12-10T00:00:00Z", revoked_at: null,
  },
  secret: SECRET,
};

/** GET answers by path; a list answers each call in turn and then repeats its last item. */
type Routes = Record<string, unknown | unknown[][]>;

const token = (id: string, name: string, scopes: string[], last_used_at: string | null = null) => ({
  ...CREATED.token, id, name, scopes, last_used_at,
});
const IDE_TOKEN = token("t-ide", "Laptop", ["mcp_read"]);
const RUNNER = token("t-run", "Runner", ["runner"]);

const project = (id: string, key: string, name: string, depends_on: { id: string; key: string; name: string }[] = []) => ({
  id, key, name, description: "", status: "active", depends_on,
});
const RULE_ROUTES: Routes = {
  "/api/projects": [[
    project("p-svip", "SVIP", "SalsaVIP", [
      { id: "p-hlw", key: "HLW", name: "HaloLive Web" },
      { id: "p-old", key: "OLD", name: "Old project" },
    ]),
    project("p-sw", "SW", "SalsaWeb"),
  ]],
  "/api/kb/spaces": [[
    { id: "s-team", kind: "team", name: "Team space", team_id: "team", project_id: null, can_write: true },
    { id: "s-svip", kind: "project", name: "SalsaVIP space", team_id: null, project_id: "p-svip", can_write: true },
  ]],
  "/api/questions/targets": [[
    { key: "SVIP", name: "SalsaVIP" },
    { key: "HLW", name: "HaloLive Web" },
    { key: "SW", name: "SalsaWeb" },
  ]],
};

function renderTab(routes: Routes = {}) {
  const calls: Record<string, number> = {};
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") return new Response(JSON.stringify(CREATED), { status: 201 });
    const route = routes[url];
    const n = (calls[url] = (calls[url] ?? 0) + 1);
    const body = isSequence(route) ? route[Math.min(n, route.length) - 1] : (route ?? []);
    return new Response(JSON.stringify(body), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ConnectTab />
    </QueryClientProvider>,
  );
  return fetchMock;
}

const isSequence = (r: unknown): r is unknown[][] => Array.isArray(r) && r.length > 0 && r.every(Array.isArray);

const postBody = (fetchMock: ReturnType<typeof renderTab>) => {
  const post = fetchMock.mock.calls.find(([u, init]) => u === "/api/tokens" && init?.method === "POST");
  return post ? JSON.parse(String(post[1]?.body)) : undefined;
};

const TOOLS = [
  { tab: "Claude Code", blocks: ["Claude Code command"] },
  { tab: "Codex", blocks: ["Codex config", "Codex token"] },
  { tab: "Cursor", blocks: ["Cursor config"] },
  { tab: "VS Code", blocks: ["VS Code config"] },
  { tab: "OMP", blocks: ["OMP config"] },
];

/** The text of every block of every tool, opening each tool's tab in turn. */
async function allBlocks() {
  const out: Record<string, string> = {};
  for (const { tab, blocks } of TOOLS) {
    await userEvent.click(screen.getByRole("tab", { name: tab }));
    for (const b of blocks) out[b] = (screen.getByRole("textbox", { name: b }) as HTMLTextAreaElement).value;
  }
  return out;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ConnectTab", () => {
  it("creates a Read and ask token by default and shows it once", async () => {
    const fetchMock = renderTab();
    expect(screen.getByRole("heading", { name: "1. Create a token" })).toBeTruthy();
    expect(screen.getByRole("radio", { name: "Read and ask (recommended for IDEs)" })).toBeChecked();
    expect(screen.getByLabelText("Name")).toHaveValue("My IDE");
    await userEvent.click(screen.getByRole("button", { name: "Create token" }));
    await waitFor(() => expect(postBody(fetchMock)).toEqual({ name: "My IDE", scopes: ["mcp_read"], expires_in_days: null }));
    expect(await screen.findByLabelText("Your token")).toHaveValue(SECRET);
    expect(screen.getByText("You won't see this token again.")).toBeTruthy();
  });

  it("creates a Knowledge token", async () => {
    const fetchMock = renderTab();
    await userEvent.click(screen.getByRole("radio", { name: "Knowledge (also writes the Knowledge Base)" }));
    await userEvent.clear(screen.getByLabelText("Name"));
    await userEvent.type(screen.getByLabelText("Name"), "Laptop");
    await userEvent.selectOptions(screen.getByLabelText("Expires"), "90");
    await userEvent.click(screen.getByRole("button", { name: "Create token" }));
    await waitFor(() => expect(postBody(fetchMock)).toEqual({ name: "Laptop", scopes: ["mcp_knowledge"], expires_in_days: 90 }));
  });

  it("puts the real host and token in every block", async () => {
    renderTab();
    expect(screen.getByRole("heading", { name: "2. Add MegooColab to your tool" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Create token" }));
    await screen.findByLabelText("Your token");
    const blocks = await allBlocks();
    const url = `${window.location.origin}/api/mcp`;
    for (const [label, value] of Object.entries(blocks)) {
      if (label !== "Codex token") expect(value, label).toContain(url);
      if (label !== "Codex config") expect(value, label).toContain(SECRET);
    }
  });

  it("shows <your token> without a fresh token", async () => {
    renderTab();
    const blocks = await allBlocks();
    for (const [label, value] of Object.entries(blocks)) {
      if (label !== "Codex config") expect(value, label).toContain("<your token>");
    }
  });

  it("asks for a token first", () => {
    renderTab();
    expect(screen.getByRole("heading", { name: "3. Test connection" })).toBeTruthy();
    expect(screen.getByText("Create a token above first.")).toBeTruthy();
  });

  it("Test connection says when no call came yet", async () => {
    const fetchMock = renderTab({ "/api/tokens": [[RUNNER, IDE_TOKEN]] });
    expect(await screen.findByRole("option", { name: "Laptop" })).toBeTruthy();
    expect(screen.queryByRole("option", { name: "Runner" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Test connection" }));
    expect(
      await screen.findByText(
        "No call from this token yet. Add it to your tool, ask your agent to call whoami, then test again.",
      ),
    ).toBeTruthy();
    expect(fetchMock.mock.calls.filter(([u]) => u === "/api/tokens")).toHaveLength(2);
  });

  it("Test connection shows the last call", async () => {
    const twoMinutesAgo = new Date(Date.now() - 2 * 60_000 - 5_000).toISOString();
    renderTab({ "/api/tokens": [[IDE_TOKEN], [{ ...IDE_TOKEN, last_used_at: twoMinutesAgo }]] });
    await screen.findByRole("option", { name: "Laptop" });
    await userEvent.click(screen.getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText("Connected: this token last called MegooColab 2 m ago.")).toBeTruthy();
  });

  it("builds the rule block for the picked project and strictness", async () => {
    renderTab(RULE_ROUTES);
    expect(screen.getByRole("heading", { name: "4. Make it a rule for your team" })).toBeTruthy();
    const block = () => (screen.getByRole("textbox", { name: "Rule block" }) as HTMLTextAreaElement).value;
    await waitFor(() => expect(block()).toContain('Its Knowledge Base space is "SalsaVIP space".'));
    expect(screen.getByRole("radio", { name: "Always check MegooColab first" })).toBeChecked();
    expect(block()).toContain('- Start each session with `project_brief("SVIP")`.');
    expect(block()).toContain("- It depends on HLW (HaloLive Web). Before you change");
    expect(
      screen.getByText(
        "Paste it into CLAUDE.md, AGENTS.md or .cursor/rules. This file makes it a firm rule for the whole team; the server's own instructions are only a default.",
      ),
    ).toBeTruthy();

    await userEvent.click(screen.getByRole("radio", { name: "Check when needed" }));
    expect(block()).toContain('- When you need to know how this project works, call `project_brief("SVIP")`');

    await userEvent.selectOptions(screen.getByLabelText("Project"), "SW");
    expect(block()).toContain("This repository is the MegooColab project SW (SalsaWeb).\n");
    expect(block()).not.toContain("Knowledge Base space");
    expect(block()).not.toContain("depends on");
  });

  it("leaves archived dependencies out", async () => {
    renderTab(RULE_ROUTES);
    const block = () => (screen.getByRole("textbox", { name: "Rule block" }) as HTMLTextAreaElement).value;
    await waitFor(() => expect(block()).toContain("- It depends on HLW (HaloLive Web). "));
    expect(block()).not.toContain("OLD");
  });

  it("says when there is no project", async () => {
    renderTab();
    expect(await screen.findByText("You have no projects yet.")).toBeTruthy();
    expect(screen.queryByRole("textbox", { name: "Rule block" })).toBeNull();
  });
});
