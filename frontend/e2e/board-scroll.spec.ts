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

test("a task added in a long column shows above its Add box", async ({ page }) => {
  const long = await open(page);
  const add = page.getByLabel("New task in Backlog");
  await add.fill("Fresh card");
  await add.press("Enter");
  await expect(add).toHaveValue("");
  await expect(long.getByText("Fresh card", { exact: true })).toBeInViewport();
});

test("a focused card in a long column scrolls into view with its whole focus ring", async ({ page }) => {
  const long = await open(page);
  const last = long.locator(":scope > li").last();
  await last.focus();
  await expect(last).toBeInViewport();
  // the focus ring is a 2 px outline around the card: all of it stays inside the card list
  const l = (await long.boundingBox())!;
  const c = (await last.boundingBox())!;
  expect(c.y - 2).toBeGreaterThanOrEqual(l.y);
  expect(c.y + c.height + 2).toBeLessThanOrEqual(l.y + l.height);
  expect(c.x - 2).toBeGreaterThanOrEqual(l.x);
  expect(c.x + c.width + 2).toBeLessThanOrEqual(l.x + l.width);
});

test("on a phone each column scrolls its own cards too", async ({ browser, page }) => {
  await seed(page);
  const ctx = await browser.newContext({
    storageState: await page.context().storageState(), viewport: { width: 375, height: 653 }, isMobile: true, hasTouch: true,
  });
  const p = await ctx.newPage();
  const long = await open(p); // seed() sees BSC exists and only checks the sign-in
  const area = p.locator("[data-board-area]");
  expect((await area.boundingBox())!.height).toBeGreaterThanOrEqual(383); // the 24 rem floor
  await area.evaluate((el) => el.scrollIntoView({ block: "end" }));
  const y = await p.evaluate(() => window.scrollY);
  await long.evaluate((el) => el.scrollTo({ top: 400 }));
  await expect.poll(() => long.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
  expect(await p.evaluate(() => window.scrollY)).toBe(y);
  await expect(column(p, "Backlog").locator("header")).toBeInViewport();
  await expect(p.getByLabel("New task in Backlog")).toBeInViewport();
  expect(await p.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1)).toBe(true);
  await ctx.close();
});

test("a card dragged to the bottom edge of a long column scrolls that column and lands at its end", async ({ page }) => {
  test.setTimeout(120_000);
  const long = await open(page);
  await long.evaluate((el) => el.scrollTo({ top: 0 }));
  const backlog = await columnId(page.request, "Backlog");
  const card = column(page, "To Do").getByRole("button", { name: /Short 1$/ });
  const from = (await card.boundingBox())!;
  const to = (await long.boundingBox())!;
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
  await page.mouse.down();
  await page.mouse.move(from.x + from.width / 2 + 20, from.y + from.height / 2, { steps: 5 });
  await page.mouse.move(to.x + to.width / 2, to.y + to.height - 10, { steps: 15 }); // near its bottom edge, held
  await expect.poll(() => long.evaluate((el) => el.scrollTop + el.clientHeight >= el.scrollHeight - 2), { timeout: 20_000 }).toBe(true);
  const add = (await page.getByLabel("New task in Backlog").boundingBox())!;
  await page.mouse.move(to.x + to.width / 2, add.y + add.height / 2, { steps: 5 }); // below the last card
  await page.mouse.up();
  await expect.poll(async () => {
    const tasks = (await (await page.request.get("/api/projects/BSC/tasks")).json()) as { title: string; column_id: string; position: number }[];
    return tasks.filter((t) => t.column_id === backlog).sort((a, b) => a.position - b.position).at(-1)?.title;
  }).toBe("Short 1");
});
