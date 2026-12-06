# MC-301 plan: each board column scrolls on its own

## Goal
On a project's board the page no longer scrolls; the board area fills the window under the filters, every column scrolls its own cards, and each column's header (top) and Add box (bottom) stay visible.

## Architecture
`Board` sizes its root to the window with the existing `useFillWindow` hook (24 rem floor) and becomes a flex column; `ScrollX` takes the rest and its scroller is `h-full`, so the stretched columns fill it. In `Column`, the card list (`<ul data-card-list>`) is the only scroller (`flex-1 min-h-24 overflow-y-auto`). The header and the Add box sit outside it, each with a divider that shows while cards are hidden past that edge. After a create from its own Add box, the column scrolls its list to the end. All changes are in `frontend/`. `boardCollision`, `moveTarget`, `ScrollX` and `useFillWindow` stay unchanged.

## File map
| File | Change |
| --- | --- |
| `frontend/src/components/board/Column.tsx` | `min-h-0` section; header `shrink-0` with a divider while scrolled; card list scrolls (`data-card-list`, `scroll-py-2`, stable gutter); Add box moved below the list in a `shrink-0` wrapper with a divider while more cards are below; scroll state (`data-scrolled`, `data-more`); scroll to the end after a create |
| `frontend/src/components/board/QuickCreate.tsx` | padding only: `px-2` becomes `p-2` |
| `frontend/src/components/board/__tests__/Column.test.tsx` | new: scroll container classes, Add box after and outside the `<ul>`, none for viewers, scroll to the end after a create |
| `frontend/src/components/board/Board.tsx` | `useFillWindow` on the root (`data-board-area`, `flex flex-col gap-2`); error `shrink-0`; `ScrollX className="min-h-0 flex-1" innerClassName="flex h-full gap-3 pb-4"`. Only if step 5's test fails: `useEdgeScroll` and/or `MeasuringStrategy.Always` |
| `frontend/src/components/board/useEdgeScroll.ts` | new **only if step 5's drag test fails** with dnd-kit's default auto-scroll |
| `frontend/e2e/board-scroll.spec.ts` | new: project BSC with 40 cards in Backlog and 3 in To Do; checks the page, the columns, adding a task, focus, the phone layout and dragging |
| `frontend/e2e/board-drag.spec.ts` | drop the "taller than 1,500 px" assertion; drop low in the target column; assert the column is not taller than the window |

## Commands (from `frontend/`)
- Install once if `node_modules` is missing: `npm ci`
- Vitest: `npx vitest run src/components/board`
- Types: `npx tsc --noEmit`
- Lint: `npx eslint <changed files>`
- Playwright (builds a fresh stack each time): `megoocolab-runner services run e2e -- npx playwright test <files> --reporter=line`

## Reference code

### Column.tsx (after steps 1 and 2)
```tsx
"use client";

import { useDroppable } from "@dnd-kit/core";
import { SortableContext, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { CATEGORY_LABEL } from "@/components/project/ColumnEditor";
import type { Column as ColumnT, Task } from "@/lib/types";

import { QuickCreate } from "./QuickCreate";
import { SortableTaskCard } from "./TaskCard";

export function BoardColumn({ column, tasks, userNames, canWrite, onOpen, onCreate }: { /* props unchanged */ }) {
  const { setNodeRef, isOver } = useDroppable({ id: `column:${column.id}`, data: { columnId: column.id } });
  const list = useRef<HTMLUListElement | null>(null);
  // the card list's hidden edges: scrolled from its top, more cards below
  const [edges, setEdges] = useState({ scrolled: false, more: false });
  const measure = () => {
    const el = list.current;
    if (!el) return;
    const scrolled = el.scrollTop > 0;
    const more = el.scrollTop + el.clientHeight < el.scrollHeight - 1;
    setEdges((e) => (e.scrolled === scrolled && e.more === more ? e : { scrolled, more }));
  };
  useEffect(() => {
    const el = list.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const seen = new ResizeObserver(measure);
    seen.observe(el);
    return () => seen.disconnect();
  }, []);
  useEffect(measure, [tasks.length]);

  // step 2: after a create from this Add box, show the new card (it goes to the column's end) right above the box
  const count = useRef(tasks.length);
  const endAfter = useRef<number | null>(null); // the card count a successful create started from
  const toEnd = () => list.current?.scrollTo({ top: list.current.scrollHeight });
  useLayoutEffect(() => {
    count.current = tasks.length;
    if (endAfter.current != null && tasks.length > endAfter.current) {
      endAfter.current = null;
      toEnd();
    }
  }, [tasks.length]);
  async function create(title: string) {
    const before = tasks.length;
    endAfter.current = null;
    await onCreate(title); // a failure throws: no scroll
    if (count.current > before) toEnd(); // the refetch already drew the card
    else endAfter.current = before;
  }

  return (
    <section
      ref={setNodeRef} // the whole column takes a card: its header and its empty space too
      aria-label={`${column.name} column`}
      data-scrolled={edges.scrolled || undefined}
      data-more={edges.more || undefined}
      className={`flex min-h-0 w-72 max-w-[calc(100vw-3rem)] shrink-0 flex-col rounded border bg-surface-2/50 ${isOver ? "border-cyan" : "border-line"}`}
    >
      <header className={`flex shrink-0 items-center gap-2 border-b px-3 pt-3 pb-2 ${edges.scrolled ? "border-line" : "border-transparent"}`}>
        {/* h2, count, sr-only category: unchanged */}
      </header>
      <SortableContext id={column.id} items={tasks.map((t) => t.key)} strategy={verticalListSortingStrategy}>
        <ul
          ref={list}
          data-card-list
          onScroll={measure}
          // scroll-py-2: a card focused by keyboard scrolls in with room for its focus ring
          className="flex min-h-24 flex-1 scroll-py-2 flex-col gap-2 overflow-y-auto p-2 [scrollbar-gutter:stable]"
        >
          {/* SortableTaskCard map: unchanged */}
        </ul>
      </SortableContext>
      {canWrite && (
        <div className={`shrink-0 border-t ${edges.more ? "border-line" : "border-transparent"}`}>
          <QuickCreate columnName={column.name} onCreate={create} />
        </div>
      )}
    </section>
  );
}
```
In step 1, `QuickCreate` gets `onCreate={onCreate}`. Step 2 switches it to `create`.

### Board.tsx return (step 3)
```tsx
const area = useRef<HTMLDivElement | null>(null);
useFillWindow(area); // import { useFillWindow } from "@/components/task/fillWindow"
...
<div ref={area} data-board-area className="flex flex-col gap-2">
  {error && <p role="alert" className="shrink-0 text-sm text-pink">{error}</p>}
  <DndContext /* unchanged */>
    <ScrollX className="min-h-0 flex-1" innerClassName="flex h-full gap-3 pb-4">
      {/* columns unchanged */}
    </ScrollX>
    <DragOverlay>{/* unchanged */}</DragOverlay>
  </DndContext>
</div>
```

### e2e/board-scroll.spec.ts (steps 3, 4 and 5 add to it)
```ts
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
```

**Test A (step 3)**, `"the page stays put and each column scrolls its own cards"`:
```ts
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
```

**Test B (step 4)**, `"a task added in a long column shows above its Add box"`:
```ts
  const long = await open(page);
  const add = page.getByLabel("New task in Backlog");
  await add.fill("Fresh card");
  await add.press("Enter");
  await expect(add).toHaveValue("");
  await expect(long.getByText("Fresh card", { exact: true })).toBeInViewport();
```

**Test C (step 4)**, `"a focused card in a long column scrolls into view with its whole focus ring"`:
```ts
  const long = await open(page);
  const last = long.locator(":scope > li").last();
  await last.focus();
  await expect(last).toBeInViewport();
  const l = (await long.boundingBox())!;
  const c = (await last.boundingBox())!;
  expect(c.y - 2).toBeGreaterThanOrEqual(l.y);
  expect(c.y + c.height + 2).toBeLessThanOrEqual(l.y + l.height);
  expect(c.x - 2).toBeGreaterThanOrEqual(l.x);
  expect(c.x + c.width + 2).toBeLessThanOrEqual(l.x + l.width);
```

**Test D (step 4)**, `"on a phone each column scrolls its own cards too"`:
```ts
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
```
If `setupOrSignIn` fails on an already signed-in context, call `p.goto` directly in place of `open(p)`, then run the same `expect.poll`.

**Test E (step 5)**, `"a card dragged to the bottom edge of a long column scrolls that column and lands at its end"`:
```ts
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
```

### Fallback for step 5 only: `src/components/board/useEdgeScroll.ts`
```ts
"use client";

import { useEffect } from "react";

const EDGE = 48; // px from a card list's top or bottom edge where a dragged card scrolls it
const SPEED = 12; // px per frame

/** While a card is dragged, scrolls the card list under the pointer when the pointer is near its top or bottom edge:
 * dnd-kit's own auto-scroll doesn't reach the card list of a column the card is dragged into. */
export function useEdgeScroll(active: boolean): void {
  useEffect(() => {
    if (!active) return;
    let x = -1;
    let y = -1;
    let frame = 0;
    const track = (e: PointerEvent) => {
      x = e.clientX;
      y = e.clientY;
    };
    const tick = () => {
      for (const list of document.querySelectorAll<HTMLElement>("[data-card-list]")) {
        const r = list.getBoundingClientRect();
        if (x < r.left || x > r.right || y < r.top || y > r.bottom) continue;
        if (y < r.top + EDGE) list.scrollTop -= SPEED;
        else if (y > r.bottom - EDGE) list.scrollTop += SPEED;
      }
      frame = requestAnimationFrame(tick);
    };
    window.addEventListener("pointermove", track);
    frame = requestAnimationFrame(tick);
    return () => {
      window.removeEventListener("pointermove", track);
      cancelAnimationFrame(frame);
    };
  }, [active]);
}
```
In `Board`: `useEdgeScroll(dragging != null);`. dnd-kit's own `autoScroll` stays on.
Fallback for a drop that lands on the wrong card (stale rectangles): on `DndContext` add `measuring={{ droppable: { strategy: MeasuringStrategy.Always } }}` (import `MeasuringStrategy` from `@dnd-kit/core`; check the name and type in `node_modules/@dnd-kit/core/dist/types` after `npm ci`).

## Steps

### 1. Column: card list scrolls on its own, Add box at the bottom, dividers
See step detail.

### 2. Column: after a create, scroll the card list to the new card
See step detail.

### 3. Board fills the window; page-stays-put e2e; update board-drag spec
See step detail.

### 4. E2E: adding a task, keyboard focus and the phone layout
See step detail.

### 5. E2E: drag to the bottom edge auto-scrolls and lands at the end (with fallback)
See step detail.

## Final verification (from `frontend/`)
- `npm ci` (if needed), `npx tsc --noEmit`, `npx eslint src/components/board e2e/board-scroll.spec.ts e2e/board-drag.spec.ts`
- Vitest, whole suite (parallel by default): `npx vitest run`
- Playwright, whole suite (it covers foundation, workflow and agents, which use the Add box): `megoocolab-runner services run e2e -- npx playwright test --reporter=line`. Known flakes: ask-projects, mobile, workflow (rerun them).
