import { DndContext } from "@dnd-kit/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { BoardColumn } from "@/components/board/Column";
import type { Column, Task } from "@/lib/types";

// the cards' runner arrow reads the latest versions: a client that never fetches
const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } });
const renderColumn = (ui: React.ReactElement) =>
  render(ui, {
    wrapper: ({ children }) => (
      <QueryClientProvider client={client}>
        <DndContext>{children}</DndContext>
      </QueryClientProvider>
    ),
  });

const column = { id: "c1", name: "Backlog", position: 0, category: "before", task_count: 0 } as Column;

const task: Task = {
  id: "t1",
  key: "PAY-12",
  number: 12,
  project_id: "p1",
  branch_from_locked: false,
  type: "story",
  title: "Sync orders with ERP",
  description_md: "",
  column_id: "c1",
  column_category: "working",
  position: 1024,
  priority: "high",
  story_points: 5,
  due_date: null,
  assignee_user_id: "u1",
  assignee_agent_id: null,
  reporter_id: "u1",
  parent_id: null,
  sprint_id: null,
  completed_at: null,
  created_at: "2026-10-22T00:00:00Z",
  updated_at: "2026-10-22T00:00:00Z",
  labels: [{ id: "l1", name: "backend", color: "#05D9E8" }],
  subtask_count: 5,
  subtask_done_count: 2,
  links: [],
  watcher_ids: [],
  waiting_on: [],
};
const tasks = [task, { ...task, id: "t2", key: "PAY-13", number: 13, title: "Send invoices", position: 2048 }];

const props = (canWrite = true) => ({
  column,
  tasks,
  userNames: new Map<string, string>(),
  canWrite,
  onOpen: () => {},
  onCreate: vi.fn().mockResolvedValue(undefined),
});

describe("BoardColumn", () => {
  it("the card list is the column's scroller", () => {
    const { container } = renderColumn(<BoardColumn {...props()} />);
    const ul = container.querySelector("ul")!;
    expect(ul).toHaveClass("overflow-y-auto", "flex-1", "min-h-24");
    expect(ul).toHaveAttribute("data-card-list");
  });

  it("the Add box sits below the card list, outside it", () => {
    const { container } = renderColumn(<BoardColumn {...props()} />);
    const ul = container.querySelector("ul")!;
    const input = screen.getByLabelText("New task in Backlog");
    expect(ul.contains(input)).toBe(false);
    expect(ul.compareDocumentPosition(input) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("a viewer gets no Add box", () => {
    renderColumn(<BoardColumn {...props(false)} />);
    expect(screen.queryByLabelText("New task in Backlog")).toBeNull();
  });

  it("after a create the card list scrolls to its end", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollTo");
    try {
      const user = userEvent.setup();
      const onCreate = vi.fn().mockResolvedValue(undefined);
      const tree = (shown: Task[]) => <BoardColumn {...props()} tasks={shown} onCreate={onCreate} />;
      const { rerender } = renderColumn(tree(tasks.slice(0, 1)));
      const input = screen.getByLabelText("New task in Backlog");
      await user.type(input, "New{Enter}");
      await waitFor(() => expect(input).toHaveValue(""));
      expect(onCreate).toHaveBeenCalledWith("New");
      expect(scroll).not.toHaveBeenCalled(); // the refetch hasn't drawn the card yet
      rerender(tree(tasks));
      expect(scroll).toHaveBeenCalled();
    } finally {
      scroll.mockRestore();
    }
  });
});
