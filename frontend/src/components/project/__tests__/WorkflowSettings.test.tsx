import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { WorkflowSettings } from "@/components/project/WorkflowSettings";
import type { Project } from "@/lib/types";
import { AUTO_START_HELP, AUTO_START_LABEL, AUTO_START_LIMIT_LABEL } from "@/lib/workflow";

const project = {
  id: "p1",
  key: "PAY",
  status: "active",
  finishing_option: "pull_request",
  pr_review: "none",
  pr_reviewer_agent_id: null,
  commit_docs_to_repo: false,
  send_back_on_changes_requested: false,
  tolerate_known_test_failures: true,
  record_test_baseline: true,
  sprints_enabled: true,
  auto_start_next: false,
  auto_start_limit: 1,
  auto_start_by: null,
  auto_start_by_name: null,
} as Project;

function setup(canEdit: boolean, reply: Response = new Response("{}", { status: 200 }), shown: Project = project) {
  const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async (url) =>
    String(url).endsWith("/agents")
      ? new Response(JSON.stringify([{ id: "a9", name: "review-bot", status: "online", can_use: true, owner: { id: "u1", name: "Ann" } }]), { status: 200 })
      : reply.clone(),
  );
  vi.stubGlobal("fetch", fetchMock);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <WorkflowSettings project={shown} canEdit={canEdit} />
    </QueryClientProvider>,
  );
  return fetchMock;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Workflow settings", () => {
  it("says a closed project is why they cannot change, not the person's role", () => {
    setup(false, undefined, { ...project, status: "archived" } as Project);
    expect(screen.getByText("Read-only while the project is closed.")).toBeInTheDocument();
    expect(screen.queryByText("Only managers can change these.")).toBeNull();
  });

  it("saves finishing option", async () => {
    const fetchMock = setup(true);
    fireEvent.change(screen.getByLabelText("Default finishing option"), { target: { value: "merge_local" } });
    fireEvent.change(screen.getByLabelText("Pull request review"), { target: { value: "human" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/projects/PAY");
    expect(init.method).toBe("PATCH");
    expect(JSON.parse(init.body as string)).toEqual({
      finishing_option: "merge_local",
      pr_review: "human",
      pr_reviewer_agent_id: null,
      commit_docs_to_repo: false,
      send_back_on_changes_requested: false,
      tolerate_known_test_failures: true,
      record_test_baseline: true,
      auto_start_next: false,
      auto_start_limit: 1,
    });
  });

  it("the send-back checkbox saves and explains itself", async () => {
    const fetchMock = setup(true);
    const box = screen.getByLabelText("Send the task back when changes are requested on its pull request");
    expect(screen.getByText(/A 'changes requested' review, or a comment starting with \/fix, sends the task back to its agent\./)).toHaveTextContent(
      "A 'changes requested' review, or a comment starting with /fix, sends the task back to its agent. The agent fixes the code and pushes to the same pull request. At most 3 rounds, then it asks you. On GitLab, use a /fix comment.",
    );
    fireEvent.click(box);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(init.body as string)).toMatchObject({ send_back_on_changes_requested: true });
  });

  it("the known-failures checkbox saves and explains itself", async () => {
    const fetchMock = setup(true);
    const box = screen.getByLabelText("Finish when the only failing tests are known ones");
    expect(box).toBeChecked();
    expect(screen.getByText(/Off: any failing test stops the finish and asks you\./)).toBeInTheDocument();
    fireEvent.click(box);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(init.body as string)).toMatchObject({ tolerate_known_test_failures: false });
  });

  it("the read-only view shows the known-failures setting", () => {
    setup(false);
    const block = screen.getByText("Finish when the only failing tests are known ones").parentElement as HTMLElement;
    expect(within(block).getByText("On")).toBeInTheDocument();
    expect(within(block).getByText(/On: at finish, a test that also fails on the branch the task started from/)).toBeInTheDocument();
  });

  it("the test baseline checkbox saves and explains itself", async () => {
    const fetchMock = setup(true);
    const box = screen.getByLabelText("Record a test baseline when Build starts");
    expect(box).toBeChecked();
    expect(screen.getByText(/Off: no baseline, and every step needs a fully green run\./)).toBeInTheDocument();
    fireEvent.click(box);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(init.body as string)).toMatchObject({ record_test_baseline: false });
  });

  it("the read-only view shows the test baseline setting", () => {
    setup(false);
    const block = screen.getByText("Record a test baseline when Build starts").parentElement as HTMLElement;
    expect(within(block).getByText("On")).toBeInTheDocument();
    expect(within(block).getByText(/On: before step 1 changes anything, the agent runs the full test suite once/)).toBeInTheDocument();
  });

  it("pull request review: each choice explains itself, and Agent asks who reviews", async () => {
    const fetchMock = setup(true);
    expect(screen.getByRole("option", { name: "None" })).toHaveValue("none");
    expect(screen.queryByLabelText("Reviewer")).toBeNull();
    fireEvent.change(screen.getByLabelText("Pull request review"), { target: { value: "human" } });
    expect(screen.getByText(/The task waits until a person merges the pull request/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Pull request review"), { target: { value: "agent" } });
    expect(screen.getByText(/An agent reviews the pull request on the host, and merges it when it approves; changes it asks for go back to the task's agent \(at most 3 rounds, then it asks you\)\./)).toBeInTheDocument();
    const reviewer = screen.getByLabelText("Reviewer");
    expect(reviewer).toHaveValue("");
    expect(within(reviewer).getByRole("option", { name: "The task's own agent (fresh session)" })).toBeInTheDocument();
    await screen.findByRole("option", { name: "review-bot" });
    fireEvent.change(reviewer, { target: { value: "a9" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    const patch = fetchMock.mock.calls.find(([, i]) => (i as RequestInit | undefined)?.method === "PATCH") as unknown as [string, RequestInit];
    expect(JSON.parse(patch[1].body as string)).toMatchObject({ pr_review: "agent", pr_reviewer_agent_id: "a9" });
  });

  it("shows the options with their labels and help text", () => {
    setup(true);
    expect(screen.getByRole("option", { name: "Push and open a pull request" })).toHaveValue("pull_request");
    expect(screen.getByRole("option", { name: "Merge locally" })).toHaveValue("merge_local");
    expect(screen.getByRole("option", { name: "Keep the branch" })).toHaveValue("keep_branch");
    expect(screen.getByText("The task moves to Done as soon as the agent finishes; nobody reviews the pull request first.")).toBeInTheDocument();
    expect(screen.getByText(/docs\/superpowers\/specs\/KEY-design\.md/)).toBeInTheDocument();
  });

  it("says what the chosen finishing option does, and follows the choice", () => {
    setup(true);
    expect(screen.getByText(/pushes the task's branch and opens a pull request/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Default finishing option"), { target: { value: "merge_local" } });
    expect(screen.getByText(/in your own checkout on the agent's machine/)).toBeInTheDocument();
    expect(screen.queryByText(/opens a pull request \(a merge request on GitLab\)/)).toBeNull();
    fireEvent.change(screen.getByLabelText("Default finishing option"), { target: { value: "keep_branch" } });
    expect(screen.getByText(/leaves the finished work committed on its own branch/)).toBeInTheDocument();
  });

  it("is read-only text for people who cannot manage", () => {
    setup(false);
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    expect(screen.getByText("Push and open a pull request")).toBeInTheDocument();
    expect(screen.getByText(/pushes the task's branch and opens a pull request/)).toBeInTheDocument();
  });

  it("shows the server error", async () => {
    setup(true, new Response(JSON.stringify({ detail: "forbidden" }), { status: 403 }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("You don't have permission to do that."));
  });

  it("ticking auto-start shows its limit and help, and saves both", async () => {
    const fetchMock = setup(true);
    expect(screen.getByText(AUTO_START_HELP)).toBeInTheDocument();
    expect(screen.queryByLabelText(AUTO_START_LIMIT_LABEL)).toBeNull();
    const box = screen.getByLabelText(AUTO_START_LABEL);
    expect(box).not.toBeChecked();
    fireEvent.click(box);
    const limit = screen.getByLabelText(AUTO_START_LIMIT_LABEL);
    expect(limit).toHaveValue(1);
    fireEvent.change(limit, { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(init.body as string)).toMatchObject({ auto_start_next: true, auto_start_limit: 3 });
  });

  it("loads auto-start on, with its limit and who turned it on", () => {
    setup(true, undefined, { ...project, auto_start_next: true, auto_start_limit: 2, auto_start_by: "u1", auto_start_by_name: "Ann" } as Project);
    expect(screen.getByLabelText(AUTO_START_LABEL)).toBeChecked();
    expect(screen.getByLabelText(AUTO_START_LIMIT_LABEL)).toHaveValue(2);
    expect(screen.getByText("Tasks start on behalf of Ann, who turned this on.")).toBeInTheDocument();
  });

  it("auto-start says what the finishing option means for it", () => {
    setup(true);
    fireEvent.click(screen.getByLabelText(AUTO_START_LABEL));
    const merge = "With a pull request and no review, the next task starts when MegooColab sees the pull request merged.";
    const keep = "With Keep the branch nothing is merged, so no task starts next.";
    expect(screen.getByText(merge)).toBeInTheDocument();
    expect(screen.queryByText(keep)).toBeNull();
    fireEvent.change(screen.getByLabelText("Default finishing option"), { target: { value: "keep_branch" } });
    expect(screen.getByText(keep)).toHaveClass("text-amber");
    expect(screen.queryByText(merge)).toBeNull();
    fireEvent.change(screen.getByLabelText("Default finishing option"), { target: { value: "merge_local" } });
    expect(screen.queryByText(keep)).toBeNull();
    expect(screen.queryByText(merge)).toBeNull();
    fireEvent.change(screen.getByLabelText("Default finishing option"), { target: { value: "pull_request" } });
    fireEvent.change(screen.getByLabelText("Pull request review"), { target: { value: "human" } });
    expect(screen.queryByText(keep)).toBeNull();
    expect(screen.queryByText(merge)).toBeNull();
  });

  it("auto-start needs sprints", () => {
    setup(true, undefined, { ...project, sprints_enabled: false } as Project);
    expect(screen.getByLabelText(AUTO_START_LABEL)).toBeDisabled();
    expect(screen.getByText("Needs sprints")).toBeInTheDocument();
  });

  it("the read-only view shows the auto-start setting", () => {
    setup(false, undefined, { ...project, auto_start_next: true } as Project);
    const block = screen.getByText(AUTO_START_LABEL).parentElement as HTMLElement;
    expect(within(block).getByText("On, at most 1 in progress")).toBeInTheDocument();
    cleanup();
    setup(false);
    const off = screen.getByText(AUTO_START_LABEL).parentElement as HTMLElement;
    expect(within(off).getByText("Off")).toBeInTheDocument();
  });
});
