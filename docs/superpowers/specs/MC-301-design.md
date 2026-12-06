# MC-301: Board, each column scrolls on its own

## Goal
On a project's board the page no longer scrolls because one column is long. The board fills the window under the filters, every column scrolls its own cards, and the column's name and count (top) and its Add box (bottom) are always visible.

Mockup v1 shows it, in both themes and at phone width.

## Terms
- **Board area**: the row of columns, from under the filters to the bottom of the window. Avoid "board" alone for this (the board is the whole page).
- **Column header**: a column's name and count. Avoid "title bar".
- **Card list**: the `<ul>` of cards inside a column; the only part of a column that scrolls. Avoid "column body".
- **Add box**: the "Add a task" input of a column (`QuickCreate`). Avoid "+ Add task button".
- **Floor**: the smallest height the board area may have (24 rem, 384 px). In a shorter space the page scrolls by the rest.

## Decisions
No decision here is hard to reverse (all are layout in four frontend files), so there are no locked decisions.

- **The Add box moves to the bottom of the column** (your answer). Today it is under the column header; the task's "as today" was wrong. It sits outside the card list, pinned to the column's bottom edge.
- **Phones behave like the desktop, with the floor** (your answer). Rejected: no floor at all (two or three cards on a small phone, almost nothing on a phone held sideways); phones keeping today's page scroll (two layouts to keep and test).
- **The board area is sized by `useFillWindow`** (your answer), the hook Chats and the task page use. Rejected: a CSS `calc(100dvh - …)` chain (copies the top bar's height and `<main>`'s padding, and needs its own floor); making `<main>` the scroller for every page (changes how all pages scroll).
- **Scrollbar: the app's own rule** (mockup v1, assumption A, approved). Thin, hidden until the pointer is over the card list, then cyan. No board-specific scrollbar style, so the task's "line colour" bar is not built.
- **Dividers** (mockup v1, assumption B, approved): a line in the `line` colour under the column header while the card list is scrolled away from its top, and the same line above the Add box while cards are hidden below.
- **After a task is added, its card list scrolls to its end** (mockup v1, assumption C, approved), so the new card shows right above the Add box.
- **The card list keeps a stable scrollbar gutter** (`scrollbar-gutter: stable`), so cards are the same width in every column and don't get narrower the moment a list starts to scroll. Only visible where scrollbars take room (not on phones or macOS).
- **`useFillWindow` stays in `components/task/fillWindow.ts`** and is used unchanged. Chats already imports it from there.
- **`boardCollision`, `moveTarget` and `ScrollX` are not changed.**
- **No theme-specific e2e checks.** The suite has no suite-wide theme run (one check in `agents.spec.ts` emulates the colour scheme), and this change adds no colour.

## Verified facts
- The Add box is drawn under the column header, above the cards: `frontend/src/components/board/Column.tsx:39`.
- A column has no height limit and its `<ul>` grows with its cards: `Column.tsx:32,41`. The whole `<section>` is the droppable `column:<id>`: `Column.tsx:27-30`.
- The columns sit in `ScrollX` (`innerClassName="flex gap-3 pb-4"`), which scrolls sideways only: `frontend/src/components/board/Board.tsx:124`, `frontend/src/components/ui/ScrollX.tsx:63`.
- The document scrolls as a whole: the shell is `flex min-h-screen` and `<main>` has no height: `frontend/src/app/(app)/layout.tsx:27,49`. The top bar is sticky and 3 rem tall: `frontend/src/components/shell/Header.tsx:35`.
- Above the board area the heights vary: project name and tabs, the closed-project banner, the wrapping filters: `frontend/src/app/(app)/projects/[key]/layout.tsx:83-109`, `board/page.tsx:64-72`, `BoardFilters.tsx:25`.
- `useFillWindow(ref)` sizes an element to end at the window's bottom less `<main>`'s bottom padding, never under 384 px, and follows the window and anything above it: `frontend/src/components/task/fillWindow.ts`. Used by `ChatsPage.tsx:56` and `TaskPageCard.tsx:26`.
- Every scrollbar is already thin, transparent, and cyan on hover: `frontend/src/app/globals.css:158-170`.
- A new task goes to the end of its column: `backend/app/tasks/service.py:351,495` (`end_position`). `onCreate` resolves after the tasks query is refetched: `board/page.tsx:81-91`.
- A card's focus ring is a 2 px outline on the `<li>`; the card list has 8 px padding (`p-2`), so the ring fits inside the scroller: `TaskCard.tsx:177`, `Column.tsx:41`.
- Cards are always focusable (sortable attributes, or `role="button" tabIndex=0` for viewers): `TaskCard.tsx:169`.
- `boardCollision` picks the column under the pointer, then the card whose middle is nearest, or the column itself below the last card: `frontend/src/components/board/boardCollision.ts`.
- `frontend/e2e/board-drag.spec.ts:40` asserts the target column is taller than 1,500 px. That stops being true.
- Other specs reach the Add box by its label `New task in <column>` (`foundation.spec.ts:68`, `workflow.spec.ts:375,635`, `agents.spec.ts:155`); the label is kept.
- The page-doesn't-scroll assertion already exists for Chats: `frontend/e2e/chats.spec.ts:188`.
- jsdom stubs for `ResizeObserver` and `scrollTo` exist: `frontend/vitest.setup.ts:10,22`.
- dnd-kit is `@dnd-kit/core` ^6.3.1 and `@dnd-kit/sortable` ^10 (`frontend/package.json:16-17`). `DndContext` is used with its default `autoScroll`: `Board.tsx:117`.

**Not verified:** how `@dnd-kit/core` 6.3.1 auto-scrolls a scroller nested inside a column, and that it keeps card rectangles current while a list scrolls. Context7 has no documentation for that version and `node_modules` is not installed in this checkout. See Risks.

## Architecture
All changes are in `frontend/`. No backend change.

**`components/board/Board.tsx`**
- Its root `<div>` gets a ref and `useFillWindow(ref)`, and becomes a flex column (`flex flex-col gap-2`, replacing `space-y-2`).
- The error line is `shrink-0`.
- `ScrollX` takes the rest (`min-h-0 flex-1` on its wrapper) and its scroller is as tall as the wrapper, so the columns (flex items, stretched) fill it. `pb-4` stays as the room for the sideways scrollbar, which now sits at the window's bottom instead of under the longest column.
- `DndContext`, the sensors, `onDragEnd` and `DragOverlay` are unchanged.

**`components/board/Column.tsx`**
- `<section>`: adds `min-h-0` (it is already a flex column); it is stretched to the board area's height by the row.
- Column header: `shrink-0`, with a bottom border that is transparent, and `border-line` while the card list is scrolled from its top.
- Card list: `min-h-24 flex-1 overflow-y-auto [scrollbar-gutter:stable]`, keeping `flex-col gap-2 p-2`. `min-h-24` stays as its minimum height (it takes the place of `min-h-0`), so an empty column keeps its drop space.
- The Add box moves after the `SortableContext`, `shrink-0`, with a top border that shows while cards are hidden below.
- Scroll state: the column measures its card list (scrolled from the top, more below) on scroll, when the list is resized, and when its number of cards changes, the way `ScrollX.measure` does. The two flags are also set as `data-scrolled` and `data-more` on the section, for the tests.
- Scroll to a new card: the column wraps `onCreate`. When a create from its own Add box has succeeded, the next growth of its card count scrolls the card list to its end.

**`components/board/QuickCreate.tsx`**: padding only (it now needs space below it instead of above the cards). Label, placeholder and behaviour are unchanged.

**`app/(app)/projects/[key]/board/page.tsx`**: no change expected. The "No active sprint" card and the loading state don't fill the window, as the hook lives in `Board`.

## Data and interfaces
None. No new props on `Board`, `BoardColumn` or `QuickCreate`; no API change.

## Error handling and edge cases
- **Short window or small phone**: the board area stays 384 px tall and the page scrolls by the rest (the floor).
- **Closed-project banner, wrapping filters, window resize**: the hook re-measures, so the board area always ends at the window's bottom.
- **Empty or short column**: full height, Add box at its bottom edge, the whole column still takes a dropped card.
- **Viewer (can't write)**: no Add box; the card list runs to the column's bottom edge.
- **New card filtered out** (a filter hides it): the count doesn't grow, so nothing scrolls; the pending scroll is dropped at the next create.
- **Failed create**: no scroll; the Add box keeps its text as today.
- **Dragging over the column header or the Add box of a scrolled column**: `boardCollision` picks the card nearest the pointer, which can be one just hidden behind that edge. The card then lands at that edge of what is visible. Accepted.
- **Keyboard**: tabbing to a card scrolls it into view inside its card list (browser behaviour for a focused element in a scroller). No `tabindex` is added to the list: a list that scrolls always holds focusable cards.
- **Task drawer** (`?task=`): a fixed overlay, unaffected.

## Testing
**Vitest**
- New `components/board/__tests__/Column.test.tsx` (inside a `DndContext`): the card list has `overflow-y-auto`, `flex-1` and `min-h-24`; the Add box is outside the `<ul>` and after it; no Add box when `canWrite` is false; after a create resolves and the cards grow, the list is scrolled to its end.
- Existing board tests (`boardCollision`, `moveTarget`, `TaskCard`, `SortableTaskCard`, `BoardFilters`) still pass unchanged.

**Playwright**: new `e2e/board-scroll.spec.ts`, own project, sprints off, about 40 tasks in the first column and a few in another.
- Desktop (1600 x 900, the suite's default): the document's `scrollHeight` is not larger than its `clientHeight`; the long card list's `scrollHeight` is larger than its `clientHeight`.
- Wheel over the long column: its `scrollTop` grows, `window.scrollY` stays 0, the other columns' boxes and `scrollTop` don't change, the column header and the Add box are still in the viewport, and `data-scrolled` is set.
- Add a task in the long column: the new card is in the viewport.
- Focus the last card of the long column: it is in the viewport, and its outline is inside the list's box.
- Drag a card from another column to the bottom edge of the long column and hold: the list's `scrollTop` grows until its end; drop below the last card; the card is last in that column (read back from the API).
- Phone (375 x 653, touch): the long card list scrolls on its own, the board area is at least 384 px tall, the column header and the Add box are in view with the board area, and the page has no sideways scroll.

**Updated specs**
- `e2e/board-drag.spec.ts`: the "taller than 1,500 px" assertion goes. The test keeps its meaning (a card from a long column lands in the column it is let go over, wherever in it): it drops in the lower, empty part of the target column, and asserts the column is not taller than the window.
- `e2e/mobile.spec.ts` ("the board on a phone") is expected to pass unchanged.

**Checks**: `npx tsc --noEmit`, `npx eslint` on the changed files, the Vitest board tests, and the board, mobile, foundation, workflow and agents Playwright specs (they use the Add box).

## Risks
- **dnd-kit auto-scroll in the nested card list may not work as wanted** (not verified, see above), mainly for a card dragged into a *different* column. The drag test in `board-scroll.spec.ts` shows it. If it fails, the fallback is a small auto-scroll of our own in `Board` (while dragging, scroll the card list of the column under the pointer when the pointer is near its top or bottom edge), with dnd-kit's own vertical auto-scroll left on for the rest.
- **Stale card rectangles while a list scrolls during a drag** would make a drop land on the wrong card. The same drag test (drop after auto-scroll, order read back from the API) shows it.
- **`h-full` through `ScrollX`**: if the scroller doesn't take its wrapper's height in some browser, columns would be short. The desktop test's "Add box in the viewport at the column's bottom" shows it.
- **Phone columns are short** (about three cards on a small phone). This was accepted with the floor; see Deferred.

## Deferred
- **More room for columns on a phone** (for example filters folded behind one button). Reopen if the phone board feels too cramped in use.
- **Remembering each column's scroll position** when you leave the board and come back. Reopen if people ask for it.

## Out of scope
- Any change to the look of cards, columns, colours or the filters.
- Backend changes, including where a new task is placed.
- Changing `boardCollision`, `moveTarget`, `ScrollX` or `useFillWindow`.
- The Backlog page and other lists.
- Virtualising long card lists.