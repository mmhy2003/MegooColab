import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

import { setupOrSignIn } from "./helpers/auth";

/**
 * The board fills the window under its filters and every column scrolls its own cards: the page stays put, and a
 * column's name and count and its Add box stay in view. Project key BSC: 40 cards in Backlog, 3 in To Do.
 */

const WEB = { "X-Megoo-Client": "web" };

async function post<T = unknown>(request: APIRequestContext, url: string, data: unknown): Promise<T> {
  const r = await request.post(url, { data, headers: WEB });
  expect(r.ok(), `${url}: ${r.status()} ${await r.text()}`).toBeTruthy();
  return (await r.json().catch(() => null)) as T;
}

const column = (page: Page, name: string) => page.getByRole("region", { name: `${name} column` });
const cards = (page: Page, name: string) => column(page, name).locator("[data-card-list]");

async function columnId(request: APIRequestContext, name: string): Promise<string> {
  const columns = (await (await request.get("/api/projects/BSC/columns")).json()) as { id: string; name: string }[];
  return columns.find((c) => c.name === name)!.id;
}

/** Signs in and creates project BSC once (later tests and retries find it). */
async function seed(page: Page) {
  await setupOrSignIn(page);
  const request = page.request;
  if ((await request.get("/api/projects/BSC")).ok()) return;
  const me = (await (await request.get("/api/auth/me")).json()) as { user: { id: string } };
  const team = await post<{ id: string }>(request, "/api/teams", { name: "Scroll Team", description: "" });
  const members = await request.put(`/api/teams/${team.id}/members`, { data: { user_ids: [me.user.id] }, headers: WEB });
  expect(members.ok(), await members.text()).toBeTruthy();
  await post(request, "/api/projects", { key: "BSC", name: "Board Scroll", description: "", team_ids: [team.id] });
  expect((await request.patch("/api/projects/BSC", { data: { sprints_enabled: false }, headers: WEB })).ok()).toBeTruthy();
  for (let i = 1; i <= 40; i++) await post(request, "/api/projects/BSC/tasks", { title: `Long ${i}`, type: "task" });
  const todo = await columnId(request, "To Do");
  for (let i = 1; i <= 3; i++) await post(request, "/api/projects/BSC/tasks", { title: `Short ${i}`, type: "task", column_id: todo });
}

async function open(page: Page) {
  await seed(page);
  await page.goto("/projects/BSC/board");
  const long = cards(page, "Backlog");
  await expect.poll(() => long.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true);
  return long;
}

test("the page stays put and each column scrolls its own cards", async ({ page }) => {
  test.setTimeout(120_000);
  const long = await open(page);
  expect(await page.evaluate(() => document.documentElement.scrollHeight <= document.documentElement.clientHeight + 1)).toBe(true);
  const other = cards(page, "To Do");
  const otherBox = await column(page, "To Do").boundingBox();
  const box = (await long.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.wheel(0, 600);
  await expect.poll(() => long.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
  expect(await page.evaluate(() => window.scrollY)).toBe(0);
  expect(await column(page, "To Do").boundingBox()).toEqual(otherBox);
  expect(await other.evaluate((el) => el.scrollTop)).toBe(0);
  await expect(column(page, "Backlog").locator("header")).toBeInViewport();
  const add = page.getByLabel("New task in Backlog");
  await expect(add).toBeInViewport();
  await expect(column(page, "Backlog")).toHaveAttribute("data-scrolled", "true");
  // the Add box sits at the column's bottom edge
  const col = (await column(page, "Backlog").boundingBox())!;
  const addBox = (await add.boundingBox())!;
  expect(col.y + col.height - (addBox.y + addBox.height)).toBeLessThan(24);
});
