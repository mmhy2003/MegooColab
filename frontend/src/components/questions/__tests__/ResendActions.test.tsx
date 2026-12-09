import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ResendActions } from "@/components/questions/ResendActions";
import type { QuestionAgent } from "@/lib/questions";

const CLAUDE_ID = "a1111111-1111-1111-1111-111111111111";
const AGENTS: QuestionAgent[] = [
  { id: CLAUDE_ID, name: "slw-claude", program: "claude_code", state: "free", tried: "failed", waiting_for: false },
  { id: "a2222222-2222-2222-2222-222222222222", name: "slw-omp", program: "omp", state: "offline", tried: null, waiting_for: true },
];

type Call = { url: string; method: string; body: unknown };

function stubFetch({ failPost = false } = {}) {
  const calls: Call[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push({ url, method, body: init?.body ? JSON.parse(init.body as string) : undefined });
    if (url.endsWith("/agents")) return new Response(JSON.stringify(AGENTS), { status: 200 });
    if (failPost) return new Response(JSON.stringify({ detail: "retry_limit" }), { status: 409 });
    return new Response("{}", { status: 200 });
  }));
  return calls;
}

function show(props: Partial<React.ComponentProps<typeof ResendActions>> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ResendActions
        questionId="q1"
        targetKey="SLW"
        status="needs_human"
        canRetry
        canAssign
        resendsLeft={2}
        variant="buttons"
        {...props}
      />
    </QueryClientProvider>,
  );
}

const trigger = () => screen.getByRole("combobox", { name: "Ask a specific agent" });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("ResendActions", () => {
  it("offers Try again and the picker while the question is with a person, with the re-sends left", () => {
    stubFetch();
    show();
    expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
    expect(trigger()).toBeEnabled();
    expect(screen.getByText("2 of 3 re-sends left")).toBeInTheDocument();
  });

  it("a queued question offers only the picker", () => {
    stubFetch();
    show({ status: "queued", canRetry: false });
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(trigger()).toBeInTheDocument();
  });

  it("draws nothing when the viewer may do neither", () => {
    stubFetch();
    const { container } = show({ canRetry: false, canAssign: false });
    expect(container).toBeEmptyDOMElement();
  });

  it("Try again asks the server and tells the page", async () => {
    const calls = stubFetch();
    const onChanged = vi.fn();
    show({ onChanged });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(calls).toContainEqual({ url: "/api/questions/q1/retry", method: "POST", body: undefined }));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });

  it("the picker lists the agents with their state and how their try ended, and sends to the one chosen", async () => {
    const calls = stubFetch();
    const onChanged = vi.fn();
    show({ onChanged });
    await userEvent.click(trigger());
    const claude = await screen.findByRole("option", { name: /slw-claude/ });
    expect(calls).toContainEqual({ url: "/api/questions/q1/agents", method: "GET", body: undefined });
    expect(screen.getByRole("option", { name: "Any agent of SLW" })).toBeInTheDocument();
    expect(within(claude).getByText("Online")).toBeInTheDocument();
    expect(within(claude).getByText("failed")).toBeInTheDocument();
    const omp = screen.getByRole("option", { name: /slw-omp/ });
    expect(within(omp).getByText("Offline")).toBeInTheDocument();
    expect(within(omp).getByText("waiting for it")).toBeInTheDocument();
    expect(omp).toHaveAttribute("aria-disabled", "true");

    await userEvent.click(claude);
    await waitFor(() =>
      expect(calls).toContainEqual({ url: "/api/questions/q1/assign", method: "POST", body: { agent_id: CLAUDE_ID } }),
    );
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(screen.queryByRole("option", { name: /slw-claude/ })).toBeNull();
  });

  it("Any agent of the project sends it back with no preference", async () => {
    const calls = stubFetch();
    show();
    await userEvent.click(trigger());
    await userEvent.click(await screen.findByRole("option", { name: "Any agent of SLW" }));
    await waitFor(() =>
      expect(calls).toContainEqual({ url: "/api/questions/q1/assign", method: "POST", body: { agent_id: null } }),
    );
  });

  it("with no re-sends left, both are disabled and it says what is left to do", () => {
    stubFetch();
    show({ resendsLeft: 0 });
    expect(screen.getByRole("button", { name: "Try again" })).toBeDisabled();
    expect(trigger()).toBeDisabled();
    expect(screen.getByText("No re-sends left. Answer it yourself or withdraw it.")).toBeInTheDocument();
  });

  it("as links, the two actions look like the notice's other links", () => {
    stubFetch();
    show({ variant: "links" });
    expect(screen.getByRole("button", { name: "Try again" })).toHaveClass("text-cyan-ink", "underline");
    expect(trigger()).toHaveClass("text-cyan-ink", "underline");
  });

  it("a failed re-send shows the error and still tells the page", async () => {
    stubFetch({ failPost: true });
    const onChanged = vi.fn();
    show({ onChanged });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/.+/);
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });
});
