"use client";

import { useDroppable } from "@dnd-kit/core";
import { SortableContext, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { CATEGORY_LABEL } from "@/components/project/ColumnEditor";
import type { Column as ColumnT, Task } from "@/lib/types";

import { QuickCreate } from "./QuickCreate";
import { SortableTaskCard } from "./TaskCard";

export function BoardColumn({
  column,
  tasks,
  userNames,
  canWrite,
  onOpen,
  onCreate,
}: {
  column: ColumnT;
  tasks: Task[];
  userNames: Map<string, string>;
  canWrite: boolean;
  onOpen: (key: string) => void;
  onCreate: (title: string) => Promise<void>;
}) {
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

  // after a create from this Add box, show the new card (it goes to the column's end) right above the box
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
      <header
        className={`flex shrink-0 items-center gap-2 border-b px-3 pt-3 pb-2 ${edges.scrolled ? "border-line" : "border-transparent"}`}
      >
        <h2 className="font-display text-[11px] tracking-widest text-muted-foreground uppercase">{column.name}</h2>
        <span className="text-xs text-pink">{tasks.length}</span>
        <span className="sr-only">({CATEGORY_LABEL[column.category]})</span>
      </header>
      <SortableContext id={column.id} items={tasks.map((t) => t.key)} strategy={verticalListSortingStrategy}>
        <ul
          ref={list}
          data-card-list
          onScroll={measure}
          // scroll-py-2: a card focused by keyboard scrolls in with room for its focus ring
          className="flex min-h-24 flex-1 scroll-py-2 flex-col gap-2 overflow-y-auto p-2 [scrollbar-gutter:stable]"
        >
          {tasks.map((t) => (
            <SortableTaskCard
              key={t.key}
              task={t}
              assigneeName={t.assignee_user_id ? userNames.get(t.assignee_user_id) : undefined}
              canDrag={canWrite}
              onOpen={() => onOpen(t.key)}
            />
          ))}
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
