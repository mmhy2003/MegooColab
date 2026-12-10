import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/settings/agents",
  useSearchParams: () => new URLSearchParams("tab=connect"),
}));

import AgentsPage from "@/app/(app)/settings/agents/page";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("My agents, Connect your IDE", () => {
  it("?tab=connect opens the Connect your IDE tab", () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("[]")));
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AgentsPage />
      </QueryClientProvider>,
    );
    expect(screen.getByRole("tab", { name: "Connect your IDE" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("heading", { name: "1. Create a token" })).toBeVisible();
  });
});
