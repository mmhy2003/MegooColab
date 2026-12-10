import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DependsOnCard } from "@/components/project/DependsOnCard";

import { project } from "./fixture";

const TARGETS = [
  { id: "p0", key: "API", name: "Public API" },
  { id: "p1", key: "PAY", name: "Payments" },
  { id: "p2", key: "HLW", name: "HaloLive Web" },
  { id: "p3", key: "SVIP", name: "SalsaVIP" },
];
const withPay = project({ id: "p9", key: "WEB", name: "Web", depends_on: [{ id: "p1", key: "PAY", name: "Payments" }] });

function wrap(ui: ReactNode) {
  return render(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);
}

function mockFetch(patch: () => Response = () => new Response(JSON.stringify(withPay), { status: 200 })) {
  const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async (url, init) =>
    init?.method === "PATCH" ? patch() : new Response(JSON.stringify(url.endsWith("/api/questions/targets") ? TARGETS : withPay), { status: 200 }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const patches = (fetchMock: ReturnType<typeof mockFetch>) =>
  fetchMock.mock.calls.filter(([, init]) => init?.method === "PATCH").map(([url, init]) => [url, JSON.parse(String(init?.body))]);

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("DependsOnCard", () => {
  it("lists the current dependencies", () => {
    mockFetch();
    wrap(<DependsOnCard project={withPay} canEdit />);
    const card = screen.getByRole("region", { name: "Depends on" });
    expect(card).toHaveTextContent("Projects whose code or API this project uses. IDE agents and project_brief read this list.");
    expect(within(card).getByRole("list")).toHaveTextContent("PAYPayments");
  });

  it("adding a project and saving sends every id", async () => {
    const fetchMock = mockFetch();
    wrap(<DependsOnCard project={withPay} canEdit />);
    await screen.findByRole("option", { name: "HLW · HaloLive Web" });
    await userEvent.selectOptions(screen.getByLabelText("Add a project"), "p2");
    expect(screen.getByRole("list")).toHaveTextContent("HLW");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(patches(fetchMock)).toEqual([["/api/projects/WEB", { depends_on_ids: ["p1", "p2"] }]]));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
  });

  it("removing one and saving sends the rest", async () => {
    const fetchMock = mockFetch();
    wrap(<DependsOnCard project={withPay} canEdit />);
    await userEvent.click(screen.getByRole("button", { name: "Remove PAY" }));
    expect(screen.getByText("No projects yet.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(patches(fetchMock)).toEqual([["/api/projects/WEB", { depends_on_ids: [] }]]));
  });

  it("the picker leaves out the project itself and those listed", async () => {
    mockFetch();
    wrap(<DependsOnCard project={project({ id: "p0", key: "API", name: "Public API", depends_on: [{ id: "p1", key: "PAY", name: "Payments" }] })} canEdit />);
    await screen.findByRole("option", { name: "HLW · HaloLive Web" });
    const options = within(screen.getByLabelText("Add a project")).getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["Choose a project…", "HLW · HaloLive Web", "SVIP · SalsaVIP"]);
  });

  it("is read-only for someone who can't manage the project", () => {
    mockFetch();
    wrap(<DependsOnCard project={withPay} canEdit={false} />);
    expect(screen.getByRole("list")).toHaveTextContent("PAYPayments");
    expect(screen.queryByRole("button", { name: "Remove PAY" })).toBeNull();
    expect(screen.queryByLabelText("Add a project")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  });

  it("says when the list is empty", () => {
    mockFetch();
    wrap(<DependsOnCard project={project({ depends_on: [] })} canEdit={false} />);
    expect(screen.getByText("No projects yet.")).toBeInTheDocument();
  });

  it("shows a refused list", async () => {
    mockFetch(() => new Response(JSON.stringify({ detail: "invalid_dependency" }), { status: 422 }));
    wrap(<DependsOnCard project={withPay} canEdit />);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("status")).toHaveTextContent("A project can't depend on itself or on a project that doesn't exist.");
  });
});
