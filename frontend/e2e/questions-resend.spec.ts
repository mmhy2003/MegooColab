import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { expect, test, type APIRequestContext, type BrowserContext } from "@playwright/test";

import { ADMIN, setupOrSignIn } from "./helpers/auth";
import { buildBinaries, mcp, mintLinkedRunnerToken, onPrompt, say, startRunner, type RunnerHandle } from "./helpers/runner";

/**
 * End-to-end test of MC-322, re-sending a question: QRA-1 asks project QRB, whose only agent finishes without
 * an answer, so the question goes to a person with the reason. The runner comes back with an agent that does
 * answer, a person clicks "Try again" on the question page, the agent answers, and QRA-1's activity shows the
 * re-send. Needs the Go toolchain and git on the PATH, and a fresh stack (see README "Questions end-to-end
 * test"). Project keys QRA and QRB.
 */

const BASE = process.env.E2E_BASE_URL ?? "http://localhost:8080";
const WEB = { "X-Megoo-Client": "web" };
// the admin's default agent, as in the agents and workflow specs (which expect the admin to have only this one)
const AGENT_NAME = `${ADMIN.name}'s Claude Code`;

// backend/app/a2a/prompts.py ANSWER_PROMPT
const ANSWER_PROMPT = "# Answer a question from another project";

type Question = { id: string; status: string; resends_left: number; answer_md: string | null };
type Agent = { id: string; name: string; status: string };

async function post<T = unknown>(request: APIRequestContext, url: string, data: unknown): Promise<T> {
  const r = await request.post(url, { data, headers: WEB });
  expect(r.ok(), `${url}: ${r.status()} ${await r.text()}`).toBeTruthy();
  return (await r.json()) as T;
}

async function get<T = unknown>(request: APIRequestContext, url: string): Promise<T> {
  const r = await request.get(url);
  expect(r.ok(), `${url}: ${r.status()}`).toBeTruthy();
  return (await r.json()) as T;
}

function git(cwd: string, ...args: string[]): string {
  return execFileSync("git", ["-c", "user.name=E2E", "-c", "user.email=e2e@acme.io", ...args], { cwd, stdio: "pipe" })
    .toString()
    .trim();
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

test("a question that fell back to a person is tried again and answered", async ({ browser }) => {
  test.setTimeout(300_000);
  const work = mkdtempSync(join(tmpdir(), "megoo-e2e-questions-resend-"));
  leftovers.work = work;
  const bins = buildBinaries(join(work, "bin"));
  const repo = join(work, "qrb");
  mkdirSync(join(repo, "app"), { recursive: true });
  git(repo, "init", "-q");
  writeFileSync(join(repo, "app", "sign.py"), "import hmac\n\ndef sign(body, key):\n    return hmac.new(key, body, 'sha256')\n");
  git(repo, "add", ".");
  git(repo, "commit", "-q", "-m", "init");

  const ctx = await browser.newContext();
  leftovers.ctx = ctx;
  const page = await ctx.newPage();
  await setupOrSignIn(page);
  const request = page.request;

  // projects QRA (asking, with task QRA-1) and QRB (asked); the admin's agent is bound to QRB alone, auto mode
  const team = await post<{ id: string }>(request, "/api/teams", { name: "Re-send Team", description: "" });
  for (const key of ["QRA", "QRB"]) {
    await post(request, "/api/projects", { key, name: `Project ${key}`, description: "", team_ids: [team.id] });
    expect((await request.patch(`/api/projects/${key}`, { data: { sprints_enabled: false }, headers: WEB })).ok()).toBeTruthy();
  }
  await post(request, "/api/projects/QRA/tasks", { title: "Sync orders from QRB", type: "task" });
  const mine = await get<Agent[]>(request, "/api/agents/mine");
  const agent = mine.find((a) => a.name === AGENT_NAME) ?? (await post<Agent>(request, "/api/agents", { program: "claude_code" }));
  const auto = await request.patch(`/api/agents/${agent.id}`, { data: { answer_mode: "auto" }, headers: WEB });
  expect(auto.ok(), await auto.text()).toBeTruthy();
  const bound = await request.put(`/api/agents/${agent.id}/bindings`, {
    data: { bindings: [{ project_ref: "QRB", local_path: repo }] },
    headers: WEB,
  });
  expect(bound.ok(), await bound.text()).toBeTruthy();
  const runnerToken = await mintLinkedRunnerToken(request, agent.id, "Re-send runner");
  const runner = (scenario: Record<string, unknown>[]) =>
    startRunner({
      url: BASE,
      token: runnerToken,
      home: join(work, "home"),
      adapterOverride: bins.fakeAgent,
      scenario,
      runnerBin: bins.runner,
    });
  const agentStatus = async () => (await get<Agent[]>(request, "/api/agents/mine")).find((a) => a.id === agent.id)?.status;

  // 1. the only agent finishes without an answer: the question goes to a person, saying why
  leftovers.runner = runner([onPrompt(ANSWER_PROMPT, say("I could not find it."))]);
  const { question } = await post<{ question: Question }>(request, "/api/questions", {
    project_key: "QRB",
    body: "How are orders webhooks signed?",
    task_key: "QRA-1",
  });
  await expect
    .poll(async () => (await get<Question>(request, `/api/questions/${question.id}`)).status, { timeout: 60_000 })
    .toBe("needs_human");
  await page.goto(`/questions/${question.id}`);
  await expect(page.getByText("Needs a human answer")).toBeVisible();
  await expect(page.getByText("Every agent of QRB has tried.")).toBeVisible();
  await expect(page.getByText("Ended without submitting an answer.")).toBeVisible();
  await expect(page.getByText("3 of 3 re-sends left")).toBeVisible();

  // 2. the runner comes back with an agent that answers
  await leftovers.runner.stop();
  await expect.poll(agentStatus, { timeout: 30_000 }).toBe("offline");
  leftovers.runner = runner([
    onPrompt(
      ANSWER_PROMPT,
      mcp("submit_answer", {
        answer_md: "Signed with HMAC in app/sign.py.",
        citations: [{ path: "app/sign.py", start_line: 1, end_line: 3 }],
      }),
    ),
  ]);
  await expect.poll(agentStatus, { timeout: 60_000 }).toBe("online");

  // 3. "Try again" sends it back to QRB's agents, which answer it; QRA-1's activity shows the re-send
  await page.getByRole("button", { name: "Try again" }).click();
  await expect
    .poll(async () => (await get<Question>(request, `/api/questions/${question.id}`)).status, { timeout: 60_000 })
    .toBe("answered");
  await expect(page.getByText(`Answered by ${AGENT_NAME} (Root Admin)`)).toBeVisible();
  const answered = await get<Question>(request, `/api/questions/${question.id}`);
  expect(answered.resends_left).toBe(2);
  expect(answered.answer_md).toContain("Signed with HMAC in app/sign.py.");

  await page.goto("/projects/QRA/board?task=QRA-1");
  const drawer = page.getByRole("dialog", { name: "QRA-1" });
  await expect(drawer.getByText("sent Q1 back to QRB's agents")).toBeVisible();
});
