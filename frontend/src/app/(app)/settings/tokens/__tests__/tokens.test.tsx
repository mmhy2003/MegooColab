import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import TokensPage from "@/app/(app)/settings/tokens/page";

const BASE = { prefix: "mgc_abcd", expires_at: null, last_used_at: null, created_at: "2026-10-01T00:00:00Z", revoked_at: null };
const YOGA = {
  ...BASE, id: "t-yoga", name: "Yoga", scopes: ["runner", "mcp"],
  agents: [{ id: "a1", name: "Yoga Claude" }, { id: "a2", name: "Yoga Codex" }],
};
const SOLO = { ...BASE, id: "t-solo", name: "Solo", scopes: ["runner"], agents: [{ id: "a3", name: "Lone" }] };
const MCP = { ...BASE, id: "t-mcp", name: "Editor", scopes: ["mcp"], agents: [] };
const READ = { ...BASE, id: "t-read", name: "IDE", scopes: ["mcp_read"], agents: [] };
const KNOW = { ...BASE, id: "t-know", name: "Writer", scopes: ["mcp_knowledge"], agents: [] };

function renderPage() {
  const fetchMock = vi.fn(async (_url: string, init?: RequestInit) =>
    init?.method === "POST"
      ? new Response(JSON.stringify({ ...BASE, id: "t-new", name: "New", scopes: [], agents: [], secret: "mgc_secret" }), { status: 201 })
      : new Response(JSON.stringify([YOGA, SOLO, MCP, READ, KNOW]), { status: 200 }),
  );
  vi.stubGlobal("fetch", fetchMock);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <TokensPage />
    </QueryClientProvider>,
  );
  return fetchMock;
}

async function openDialog() {
  await userEvent.click(await screen.findByRole("button", { name: "New token" }));
  await userEvent.type(screen.getByLabelText("Name"), "Laptop");
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("TokensPage", () => {
  it("shows the agents linked to each token", async () => {
    renderPage();
    expect(await screen.findByText("Yoga Claude, Yoga Codex")).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "Agents" })).toBeTruthy();
  });

  it("warns how many agents a revoke unlinks", async () => {
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Revoke Yoga" }));
    expect(await screen.findByText(/2 linked agents will be unlinked and stay offline until you link them again\./)).toBeTruthy();
  });

  it("uses the singular for one agent, and says nothing for none", async () => {
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Revoke Solo" }));
    expect(await screen.findByText(/1 linked agent will be unlinked/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await userEvent.click(screen.getByRole("button", { name: "Revoke Editor" }));
    expect(await screen.findByText(/Anything using it stops working\./)).toBeTruthy();
    expect(screen.queryByText(/will be unlinked/)).toBeNull();
  });

  it("labels each scope by level", async () => {
    renderPage();
    const row = async (name: string) => (await screen.findByText(name)).closest("tr") as HTMLElement;
    expect(within(await row("IDE")).getByText("Read and ask")).toBeTruthy();
    expect(within(await row("Writer")).getByText("Knowledge")).toBeTruthy();
    expect(within(await row("Editor")).getByText("Full")).toBeTruthy();
    expect(within(await row("Solo")).getByText("Runner")).toBeTruthy();
  });

  it("creates a token with the chosen MCP access", async () => {
    const fetchMock = renderPage();
    await openDialog();
    await userEvent.click(screen.getByRole("radio", { name: "Read and ask" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Runner" }));
    await userEvent.click(screen.getByRole("button", { name: "Create token" }));
    await screen.findByText("Token created");
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
    expect(JSON.parse(String(post?.[1]?.body)).scopes).toEqual(["mcp_read", "runner"]);
  });

  it("preselects Full", async () => {
    renderPage();
    await openDialog();
    expect(within(screen.getByRole("group", { name: "MCP access" })).getByRole("radio", { name: "Full" })).toHaveProperty("checked", true);
    expect(screen.getByRole("checkbox", { name: "Runner" })).toHaveProperty("checked", false);
  });

  it("cannot create with no access", async () => {
    renderPage();
    await openDialog();
    await userEvent.click(screen.getByRole("radio", { name: "None" }));
    expect(screen.getByRole("button", { name: "Create token" })).toHaveProperty("disabled", true);
    await userEvent.click(screen.getByRole("checkbox", { name: "Runner" }));
    expect(screen.getByRole("button", { name: "Create token" })).toHaveProperty("disabled", false);
  });

  it("links to the Connect tab", async () => {
    renderPage();
    const link = await screen.findByRole("link", { name: "Connect your IDE" });
    expect(link.getAttribute("href")).toBe("/settings/agents?tab=connect");
    expect(screen.queryByText("Connect a coding tool over MCP")).toBeNull();
  });
});
