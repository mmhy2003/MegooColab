import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { expect, test, type APIRequestContext, type BrowserContext, type Page } from "@playwright/test";

import { ADMIN, setupOrSignIn } from "./helpers/auth";
import {
  buildBinaries,
  linkAgent,
  mcp,
  mintRunnerToken,
  onPrompt,
  say,
  startRunner,
  type RunnerHandle,
} from "./helpers/runner";

/**
 * End-to-end test of MC-367: two agents of one machine, the admin's Claude Code agent and an OMP agent, both bound to
 * project QTB on one clone, answer questions from QTA-1. The OMP one (the fake agent under its own scenario) can only
 * ask for MegooColab's tools through `mcp-megoocolab` and `eval`, which a read-only run denies; the Claude one calls
 * `submit_answer`. A question sent first to Claude is answered by it; one sent first to OMP is answered by Claude after
 * OMP's run, never going to a person, each agent in its own branch; My agents then says OMP can't answer. Needs the Go
 * toolchain and git on the PATH, and a fresh stack (see README "Questions end-to-end test"). Project keys QTA and QTB.
 */

const BASE = process.env.E2E_BASE_URL ?? "http://localhost:8080";
const WEB = { "X-Megoo-Client": "web" };
// the admin's default agent, as in the agents and workflow specs (which expect the admin to have only this one)
const CLAUDE_NAME = `${ADMIN.name}'s Claude Code`;
const OMP_NAME = "Two-agents OMP";
const MACHINE = "Two-agents runner";

// backend/app/a2a/prompts.py ANSWER_PROMPT
const ANSWER_PROMPT = "# Answer a question from another project";

type Question = { id: string; ref: string; status: string; answered_by: { agent: { id: string } | null } };
type Agent = { id: string; name: string; status: string };

async function post<T = unknown>(request: APIRequestContext, url: string, data: unknown): Promise<T> {
  const r = await request.post(url, { data, headers: WEB });
  expect(r.ok(), `${url}: ${r.status()} ${await r.text()}`).toBeTruthy();
  return (await r.json()) as T;
}

async function patch(request: APIRequestContext, url: string, data: unknown): Promise<void> {
  const r = await request.patch(url, { data, headers: WEB });
  expect(r.ok(), `${url}: ${r.status()} ${await r.text()}`).toBeTruthy();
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

test.describe.configure({ mode: "serial" });

const state: {
  work?: string;
  repo?: string;
  ctx?: BrowserContext;
  page?: Page;
  runner?: RunnerHandle;
  claude?: Agent;
  omp?: Agent;
  tokenId?: string;
} = {};

/** Asks QTB from QTA-1 and returns the question once it is answered, failing if it ever goes to a person. */
async function askAndWait(request: APIRequestContext, body: string): Promise<Question> {
  const { question } = await post<{ question: Question }>(request, "/api/questions", { project_key: "QTB", body, task_key: "QTA-1" });
  let last = question;
  await expect
    .poll(
      async () => {
        last = await get<Question>(request, `/api/questions/${question.id}`);
        // these two causes (MC-367) used to send it to a person: that must never happen on the way
        expect(last.status, `${last.ref} went to a person`).not.toBe("needs_human");
        return last.status;
      },
      { timeout: 90_000, intervals: [500] },
    )
    .toBe("answered");
  return last;
}

test.beforeAll(async ({ browser }) => {
  test.setTimeout(300_000);
  const work = mkdtempSync(join(tmpdir(), "megoo-e2e-questions-two-agents-"));
  state.work = work;
  const bins = buildBinaries(join(work, "bin"));
  const repo = join(work, "qtb");
  state.repo = repo;
  mkdirSync(join(repo, "app"), { recursive: true });
  git(repo, "init", "-q");
  writeFileSync(join(repo, "app", "sign.py"), "import hmac\n\ndef sign(body, key):\n    return hmac.new(key, body, 'sha256')\n");
  git(repo, "add", ".");
  git(repo, "commit", "-q", "-m", "init");

  const ctx = await browser.newContext();
  state.ctx = ctx;
  const page = await ctx.newPage();
  state.page = page;
  await setupOrSignIn(page);
  const request = page.request;

  // projects QTA (asking, with task QTA-1) and QTB (asked)
  const team = await post<{ id: string }>(request, "/api/teams", { name: "Two Agents Team", description: "" });
  for (const key of ["QTA", "QTB"]) {
    await post(request, "/api/projects", { key, name: `Project ${key}`, description: "", team_ids: [team.id] });
    await patch(request, `/api/projects/${key}`, { sprints_enabled: false });
  }
  await post(request, "/api/projects/QTA/tasks", { title: "Sync orders from QTB", type: "task" });

  // the admin's Claude Code agent and a new OMP agent: auto mode, bound to the same QTB clone, on one machine
  const mine = await get<Agent[]>(request, "/api/agents/mine");
  const claude = mine.find((a) => a.name === CLAUDE_NAME) ?? (await post<Agent>(request, "/api/agents", { program: "claude_code" }));
  state.claude = claude;
  const omp = await post<Agent>(request, "/api/agents", { program: "omp", name: OMP_NAME });
  state.omp = omp;
  const token = await mintRunnerToken(request, MACHINE);
  state.tokenId = token.id;
  for (const agent of [claude, omp]) {
    await patch(request, `/api/agents/${agent.id}`, { answer_mode: "auto" });
    const bound = await request.put(`/api/agents/${agent.id}/bindings`, {
      data: { bindings: [{ project_ref: "QTB", local_path: repo }] },
      headers: WEB,
    });
    expect(bound.ok(), await bound.text()).toBeTruthy();
    await linkAgent(request, agent.id, token.id);
  }

  state.runner = startRunner({
    url: BASE,
    token: token.secret,
    home: join(work, "home"),
    adapterOverride: bins.fakeAgent,
    runnerBin: bins.runner,
    // Claude Code answers
    scenario: [
      onPrompt(
        ANSWER_PROMPT,
        mcp("submit_answer", {
          answer_md: "Signed with HMAC in app/sign.py.",
          citations: [{ path: "app/sign.py", start_line: 1, end_line: 3 }],
        }),
      ),
    ],
    // OMP has MegooColab's tools only as its CLI and eval global, both denied in a read-only run
    scenarios: {
      omp: [
        onPrompt(
          ANSWER_PROMPT,
          { exec: { command: "mcp-megoocolab submit_answer --answer_md x" } },
          { eval: { code: "await megoocolab.submit_answer({answer_md: 'x'})" } },
          say("I could not submit."),
        ),
      ],
    },
  });
  const online = async () => {
    const agents = await get<Agent[]>(request, "/api/agents/mine");
    return [claude, omp].map((a) => agents.find((x) => x.id === a.id)?.status);
  };
  await expect.poll(online, { timeout: 60_000 }).toEqual(["online", "online"]);
});

test.afterAll(async () => {
  const { runner, ctx, page, work, claude, omp, tokenId } = state;
  if (page) {
    // later specs expect the admin's agents and machines as they left them
    if (claude) await page.request.patch(`/api/agents/${claude.id}`, { data: { answers_first: false }, headers: WEB });
    await runner?.stop();
    if (omp) {
      await expect
        .poll(async () => (await page.request.delete(`/api/agents/${omp.id}`, { headers: WEB })).status(), { timeout: 30_000 })
        .toBe(204);
    }
    if (tokenId) await page.request.delete(`/api/tokens/${tokenId}`, { headers: WEB });
  } else {
    await runner?.stop();
  }
  if (process.env.E2E_RUNNER_LOG) console.log(runner?.output());
  await ctx?.close();
  if (work) rmSync(work, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
});

test("a question sent first to the Claude Code agent is answered by it", async () => {
  test.setTimeout(120_000);
  const request = state.page!.request;
  await patch(request, `/api/agents/${state.claude!.id}`, { answers_first: true });
  await patch(request, `/api/agents/${state.omp!.id}`, { answers_first: false });

  const answered = await askAndWait(request, "How are orders webhooks signed?");
  expect(answered.answered_by.agent?.id).toBe(state.claude!.id);
});

test("a question sent first to the OMP agent is answered by the Claude Code agent, each in its own branch", async () => {
  test.setTimeout(180_000);
  const page = state.page!;
  const request = page.request;
  await patch(request, `/api/agents/${state.claude!.id}`, { answers_first: false });
  await patch(request, `/api/agents/${state.omp!.id}`, { answers_first: true });

  const answered = await askAndWait(request, "Which hash signs orders webhooks?");
  expect(answered.ref).toBe("QTB-Q2");
  expect(answered.answered_by.agent?.id).toBe(state.claude!.id);
  // one answering branch per agent, named after its id
  const branches = git(state.repo!, "branch", "--list", "megoo/QTB-Q2-*", "--format=%(refname:short)").split("\n").filter(Boolean);
  expect(branches).toHaveLength(2);
  for (const agent of [state.claude!, state.omp!]) {
    expect(branches.filter((b) => b.startsWith(`megoo/QTB-Q2-${agent.id.slice(0, 8)}-`))).toHaveLength(1);
  }

  // My agents says why the OMP agent gets no more questions
  await page.goto(`/settings/agents?agent=${state.omp!.id}`);
  const problems = page.getByRole("region", { name: OMP_NAME }).getByRole("list", { name: "Problems" });
  await expect(problems.getByText("can't call MegooColab tools in read-only runs")).toBeVisible({ timeout: 30_000 });
  await expect(problems.getByText("Questions are not sent to this agent until OMP's version changes.")).toBeVisible();
});
