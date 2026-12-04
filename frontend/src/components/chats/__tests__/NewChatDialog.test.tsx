import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }), usePathname: () => "/chats" }));

import { NewChatDialog } from "@/components/chats/NewChatDialog";

const ME = { user: { id: "u1", name: "Owen", email: "o@x.io", role: "member" } };
const PROJECTS = [{ id: "p1", key: "PAY", name: "Payments" }, { id: "p2", key: "WEB", name: "Web" }];
const AGENTS = [{ id: "a1", name: "laptop-claude", program: "claude_code", owner: { id: "u1" }, status: "online", can_use: true }];

function renderDialog(projectKey?: string, refuse?: string, hang = false) {
  const posted: unknown[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/images") {
      return new Response(JSON.stringify({ id: "img-1", filename: "a.png", size: 4, content_type: "image/png" }), { status: 201 });
    }
    if (init?.method === "POST" && hang) {
      posted.push(JSON.parse(String(init.body)));
      return new Promise<Response>(() => {});
    }
    if (init?.method === "POST" && refuse) return new Response(JSON.stringify({ detail: refuse }), { status: 409 });
    if (init?.method === "POST") {
      posted.push(JSON.parse(String(init.body)));
      return new Response(JSON.stringify({ id: "c9" }), { status: 201 });
    }
    const body = url.includes("/api/auth/me") ? ME : url.includes("/agents") ? AGENTS : PROJECTS;
    return new Response(JSON.stringify(body), { status: 200 });
  }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <NewChatDialog open onClose={() => {}} projectKey={projectKey} />
    </QueryClientProvider>,
  );
  return posted;
}

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  push.mockReset();
});

describe("NewChatDialog", () => {
  it("its fields stay inside the dialog", () => {
    renderDialog();
    expect(screen.getByRole("combobox", { name: "Project" }).closest("[data-project-select]")).toHaveClass("min-w-0");
    expect(screen.getByLabelText("Agent")).toHaveClass("min-w-0");
  });

  it("needs a message, and sends any free agent by default", async () => {
    const posted = renderDialog("PAY");
    const send = screen.getByRole("button", { name: "Start chat" });
    expect(send).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Fix the empty email crash" } });
    await waitFor(() => expect(screen.getByRole("option", { name: "laptop-claude" })).toBeInTheDocument());
    fireEvent.click(send);
    await waitFor(() => expect(posted).toEqual([{ project_key: "PAY", agent_id: null, message: "Fix the empty email crash", image_ids: [], mode: "workflow" }]));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/chats/c9"));
  });

  it("locks the project on a project's tab, and lets you pick it on the Chats page", async () => {
    renderDialog("PAY");
    expect(screen.getByRole("combobox", { name: "Project" })).toBeDisabled();
    expect(screen.getByRole("combobox", { name: "Project" })).toHaveTextContent("PAY");
    cleanup();
    const posted = renderDialog();
    const field = screen.getByRole("combobox", { name: "Project" });
    expect(field).not.toBeDisabled();
    expect(field).toHaveTextContent("Choose a project");
    fireEvent.click(field);
    fireEvent.click(await screen.findByRole("option", { name: "WEB — Web" }));
    expect(screen.getByRole("combobox", { name: "Project" })).toHaveTextContent("WEBWeb");
    fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Hello" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Start chat" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Start chat" }));
    await waitFor(() => expect(posted).toEqual([{ project_key: "WEB", agent_id: null, message: "Hello", image_ids: [], mode: "workflow" }]));
  });

  it("sends the images added to the first message", async () => {
    const posted = renderDialog("PAY");
    fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Like this" } });
    fireEvent.change(document.querySelector<HTMLInputElement>('input[type="file"]')!, {
      target: { files: [new File(["PNG"], "a.png", { type: "image/png" })] },
    });
    await waitFor(() => expect(screen.getByRole("button", { name: "Start chat" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Start chat" }));
    await waitFor(() => expect(posted).toEqual([{ project_key: "PAY", agent_id: null, message: "Like this", image_ids: ["img-1"], mode: "workflow" }]));
  });

  it("says so when the agent can't be sent images", async () => {
    renderDialog("PAY", "images_not_supported");
    fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Like this" } });
    fireEvent.change(document.querySelector<HTMLInputElement>('input[type="file"]')!, {
      target: { files: [new File(["PNG"], "a.png", { type: "image/png" })] },
    });
    await waitFor(() => expect(screen.getByRole("button", { name: "Start chat" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Start chat" }));
    expect(await screen.findByText("Update the runner on that agent's machine to send images, or send it without them."))
      .toBeInTheDocument();
  });

  it("asks how the agent should work: Workflow by default, with both descriptions", () => {
    renderDialog("PAY");
    const group = screen.getByRole("group", { name: "How should the agent work?" });
    expect(within(group).getByRole("radio", { name: /^Workflow/ })).toBeChecked();
    expect(within(group).getByRole("radio", { name: /^Freestyle/ })).not.toBeChecked();
    expect(screen.getByText("Talks it through, writes a design and a plan for you to approve, builds it step by step with reviews, then finishes as the project is set up to.")).toBeInTheDocument();
    expect(screen.getByText("Does what you ask, one reply at a time, with no design, plan or reviews. It can change files, switch branches, commit and push when you ask.")).toBeInTheDocument();
  });

  it("sends the chosen mode, and remembers it for the next chat", async () => {
    const posted = renderDialog("PAY");
    fireEvent.click(screen.getByRole("radio", { name: /^Freestyle/ }));
    fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Release it" } });
    fireEvent.click(screen.getByRole("button", { name: "Start chat" }));
    await waitFor(() => expect(posted).toEqual([{ project_key: "PAY", agent_id: null, message: "Release it", image_ids: [], mode: "freestyle" }]));
    expect(localStorage.getItem("megoo.newChatMode")).toBe("freestyle");
    cleanup();
    renderDialog("PAY");
    expect(screen.getByRole("radio", { name: /^Freestyle/ })).toBeChecked();
  });

  it("still opens with Workflow when the browser's storage throws", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("blocked"); });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("blocked"); });
    renderDialog("PAY");
    expect(screen.getByRole("radio", { name: /^Workflow/ })).toBeChecked();
    fireEvent.click(screen.getByRole("radio", { name: /^Freestyle/ }));
    expect(screen.getByRole("radio", { name: /^Freestyle/ })).toBeChecked();
  });

  it("Start chat holds the send keycap; Cancel has none", () => {
    renderDialog("MC");
    expect(screen.getByRole("button", { name: "Start chat" }).querySelector("kbd")).toHaveTextContent("Ctrl ↵");
    expect(screen.getByRole("button", { name: "Cancel" }).querySelector("kbd")).toBeNull();
  });

  it.each([
    ["Ctrl", { ctrlKey: true }],
    ["⌘", { metaKey: true }],
  ])("%s+Enter in the message starts the chat once", async (_name, mods) => {
    const posted = renderDialog("MC");
    const box = screen.getByLabelText("Message");
    fireEvent.change(box, { target: { value: "Fix the login page" } });
    fireEvent.keyDown(box, { key: "Enter", ...mods });
    await waitFor(() => expect(posted).toEqual([{ project_key: "MC", agent_id: null, message: "Fix the login page", image_ids: [], mode: "workflow" }]));
  });

  it("plain Enter, an empty message, or no project starts nothing", async () => {
    const posted = renderDialog("MC");
    let box = screen.getByLabelText("Message");
    fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
    fireEvent.change(box, { target: { value: "Fix the login page" } });
    fireEvent.keyDown(box, { key: "Enter" });
    await new Promise((r) => setTimeout(r, 20));
    expect(posted).toEqual([]);
    cleanup();
    const noProject = renderDialog();
    box = screen.getByLabelText("Message");
    fireEvent.change(box, { target: { value: "Fix the login page" } });
    fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
    await new Promise((r) => setTimeout(r, 20));
    expect(noProject).toEqual([]);
  });

  it("Ctrl+Enter twice while starting starts one chat", async () => {
    const posted = renderDialog("MC", undefined, true);
    const box = screen.getByLabelText("Message");
    fireEvent.change(box, { target: { value: "Fix the login page" } });
    fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
    fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
    await waitFor(() => expect(posted).toHaveLength(1));
    await new Promise((r) => setTimeout(r, 20));
    expect(posted).toHaveLength(1);
  });
});
