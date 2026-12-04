import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { expect, test, type APIRequestContext, type BrowserContext } from "@playwright/test";

import { ADMIN, setupOrSignIn } from "./helpers/auth";
import { buildBinaries, mcp, mintLinkedRunnerToken, onPrompt, say, startRunner, type RunnerHandle } from "./helpers/runner";

/**
 * A freestyle chat on project CHM: asked for a mockup of the settings page, the agent shows v1, and the chat's thread
 * draws it in its row with the version switcher. Asked for a bigger header, it shows v2 (the panel moves to v2's row,
 * and v1's row offers View) and asks which density, with a question mockup (v3) whose click preselects a choice that
 * Send answer sends. Needs the Go toolchain and git on the PATH.
 */

const BASE = process.env.E2E_BASE_URL ?? "http://localhost:8080";
const WEB = { "X-Megoo-Client": "web" };
const AGENT_NAME = `${ADMIN.name}'s Claude Code`;
const KEY = "CHM-1";
const FREESTYLE = "# Freestyle: do what the person asks, one turn at a time";
const HTML = (label: string) => `<!doctype html><html><body><h1>${label}</h1></body></html>`;
const CHOICES_HTML = `<!doctype html><html><body><button data-megoo-choice="a">Compact</button><button data-megoo-choice="b">Roomy</button></body></html>`;

// a later turn's prompt holds the earlier messages too, so the newest turn's block comes first and ends the turn
const END_TURN = { stop: "end_turn" };

const SCENARIO = [
  onPrompt(
    FREESTYLE,
    onPrompt("Which density?", say("Compact it is."), END_TURN),
    onPrompt(
      "Make the header bigger",
      mcp("show_mockup", { key: KEY, html: HTML("Settings v2"), title: "Bigger header" }),
      mcp("ask_human", {
        key: KEY,
        question: "Which density?",
        choices: [{ id: "a", label: "Compact", recommended: true }, { id: "b", label: "Roomy" }],
        mockup_html: CHOICES_HTML,
        mockup_title: "Density",
        mockup_choices: ["a", "b"],
      }),
      say("v2 has a bigger header; pick a density."),
      END_TURN,
    ),
    onPrompt(
      "Show me a mockup of the settings page",
      mcp("show_mockup", { key: KEY, html: HTML("Settings v1"), title: "Settings" }),
      say("Here is v1 of the settings page."),
    ),
  ),
];

async function post<T = unknown>(request: APIRequestContext, url: string, data: unknown): Promise<T> {
  const r = await request.post(url, { data, headers: WEB });
  expect(r.ok(), `${url}: ${r.status()} ${await r.text()}`).toBeTruthy();
  return (await r.json().catch(() => null)) as T;
}

async function get<T = unknown>(request: APIRequestContext, url: string): Promise<T> {
  const r = await request.get(url);
  expect(r.ok(), `${url}: ${r.status()}`).toBeTruthy();
  return (await r.json()) as T;
}

function git(cwd: string, ...args: string[]): string {
  return execFileSync("git", ["-c", "user.name=E2E", "-c", "user.email=e2e@acme.io", ...args], { cwd, stdio: "pipe" }).toString();
}

const leftovers: { runner?: RunnerHandle; ctx?: BrowserContext; work?: string } = {};

test.afterEach(async () => {
  const { runner, ctx, work } = leftovers;
  delete leftovers.runner;
  delete leftovers.ctx;
  delete leftovers.work;
  await runner?.stop();
  if (process.env.E2E_RUNNER_LOG) console.log(runner?.output());
  await ctx?.close();
  if (work) rmSync(work, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
});

test("an agent shows mockups in a freestyle chat's thread", async ({ browser }) => {
  test.setTimeout(240_000);
  const work = mkdtempSync(join(tmpdir(), "megoo-e2e-chat-mockups-"));
  leftovers.work = work;
  const ctx = await browser.newContext();
  leftovers.ctx = ctx;
  const ui = await ctx.newPage();
  await setupOrSignIn(ui);
  const request = ui.request;

  const me = (await get<{ user: { id: string } }>(request, "/api/auth/me")).user.id;
  const team = await post<{ id: string }>(request, "/api/teams", { name: "Chat Mockups Team", description: "" });
  expect((await request.put(`/api/teams/${team.id}/members`, { data: { user_ids: [me] }, headers: WEB })).ok()).toBeTruthy();
  await post(request, "/api/projects", { key: "CHM", name: "Chat Mockups", description: "", team_ids: [team.id] });
  const bins = buildBinaries(join(work, "bin"));
  const repo = join(work, "repo");
  mkdirSync(repo);
  git(repo, "init", "-q");
  writeFileSync(join(repo, "README.md"), "# demo\n");
  git(repo, "add", ".");
  git(repo, "commit", "-q", "-m", "init");
  type Agent = { id: string; name: string; status: string };
  const mine = await get<Agent[]>(request, "/api/agents/mine");
  const agent = mine.find((a) => a.name === AGENT_NAME) ?? (await post<Agent>(request, "/api/agents", { program: "claude_code" }));
  const bound = await request.put(`/api/agents/${agent.id}/bindings`, {
    data: { bindings: [{ project_ref: "CHM", local_path: repo }] },
    headers: WEB,
  });
  expect(bound.ok(), await bound.text()).toBeTruthy();
  const token = await mintLinkedRunnerToken(request, agent.id, "ChatMockups");
  leftovers.runner = startRunner({
    url: BASE, token, home: join(work, "home"), adapterOverride: bins.fakeAgent, scenario: SCENARIO, runnerBin: bins.runner,
  });
  await expect
    .poll(async () => (await get<Agent[]>(request, "/api/agents/mine")).find((a) => a.id === agent.id)?.status, { timeout: 20_000 })
    .toBe("online");

  // 1. start a freestyle chat that asks for a mockup
  await ui.goto("/projects/CHM/chats");
  await ui.getByRole("button", { name: "New chat" }).click();
  await ui.getByRole("group", { name: "How should the agent work?" }).getByLabel("Freestyle").check();
  await ui.getByLabel("Message").fill("Show me a mockup of the settings page");
  await ui.getByRole("button", { name: "Start chat" }).click();
  await expect(ui).toHaveURL(/\/chats\/[0-9a-f-]{36}$/);

  // 2. the reply, and v1 in the thread with the version switcher; no Mockups section above the thread
  const view = ui.getByRole("main");
  await expect(view.getByText("Here is v1 of the settings page.")).toBeVisible({ timeout: 60_000 });
  const activity = view.getByRole("region", { name: "Activity" });
  await expect(activity.locator('iframe[title="Mockup v1: Settings"]')).toBeVisible();
  await expect(activity.getByRole("group", { name: "Mockup versions" })).toBeVisible();
  await expect(view.getByRole("heading", { name: "Mockups", exact: true })).toHaveCount(0);

  // 3. the next turn shows v2: the panel moves to its row, the question's v3 is counted, and v1's row offers View
  await view.getByRole("textbox", { name: `Message ${AGENT_NAME}` }).fill("Make the header bigger");
  await view.getByRole("button", { name: "Send", exact: true }).click();
  await expect(view.getByText("Which density?").first()).toBeVisible({ timeout: 60_000 });
  const panel = view.locator("[data-mockup-panel]");
  await expect(panel.locator('iframe[title="Mockup v2: Bigger header"]')).toBeVisible();
  await expect(panel).toContainText("v2 of 3");
  const viewV1 = view.getByRole("button", { name: "View mockup v1" });
  await expect(viewV1).toBeVisible();

  // 4. View on v1's row shows v1 in the panel
  await viewV1.click();
  await expect(panel.locator('iframe[title="Mockup v1: Settings"]')).toBeVisible();

  // 5. the question's own mockup: a click preselects Compact, and Send answer sends it
  const question = view.getByRole("listitem").filter({ hasText: "Which density?" });
  const choices = question.frameLocator('iframe[title="Mockup v3: Density"]');
  await choices.locator('[data-megoo-choice="a"]').click();
  await expect(question.getByRole("button", { name: /^Compact/ })).toHaveAttribute("aria-pressed", "true");
  await view.getByRole("button", { name: "Send answer" }).click();
  await expect(view.getByText(/answered: Compact/)).toBeVisible();
  await expect(view.getByText("Compact it is.")).toBeVisible({ timeout: 60_000 });

  // 6. the chat's mockups: two shown, the third came with the question
  const mockups = await get<{ version: number; from_question: boolean }[]>(request, `/api/tasks/${KEY}/mockups`);
  expect(mockups.map((m) => m.version)).toEqual([1, 2, 3]);
  expect(mockups.map((m) => m.from_question)).toEqual([false, false, true]);
});
