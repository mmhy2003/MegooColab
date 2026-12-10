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

function renderTab() {
  const fetchMock = vi.fn(async (_url: string, init?: RequestInit) =>
    init?.method === "POST"
      ? new Response(JSON.stringify(CREATED), { status: 201 })
      : new Response("[]", { status: 200 }),
  );
  vi.stubGlobal("fetch", fetchMock);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ConnectTab />
    </QueryClientProvider>,
  );
  return fetchMock;
}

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
});
