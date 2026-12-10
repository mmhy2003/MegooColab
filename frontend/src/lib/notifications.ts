"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";
import type { components } from "@/lib/api-types";
import { dashboardKeys } from "@/lib/dashboard";

type S = components["schemas"];

export type Notification = S["NotificationOut"];
export type NotificationPref = S["NotificationPrefIO"];
export type NotificationKind = NotificationPref["kind"];

export const PAGE = 50;

export const KIND_LABELS: Record<NotificationKind, string> = {
  needs_you: "A task or answer needs me",
  assigned: "Assigned to me",
  mentioned: "Mentioned in a comment",
  agent_offline: "My agent went offline mid-task",
  question_waiting: "A question waits for an answer",
  agent_replied: "An agent replied in my freestyle chat",
  task_done: "A task assigned to me or my agent is done",
  team_task_done: "A task in my team's projects is done",
  question_answered: "A question I asked was answered",
};

/** A line under a kind's label, where the label alone doesn't say when it comes. */
export const KIND_HINTS: Partial<Record<NotificationKind, string>> = {
  task_done: "Moved into a Done column",
  team_task_done: "Any task, whoever worked on it",
  question_answered: "Asked from the web app or your IDE",
};

/** Every notifications query starts with "notifications", so one invalidation (notification.* events) refreshes
 * the bell, the list and the preferences. */
export const notificationKeys = {
  all: ["notifications"] as const,
  count: () => ["notifications", "count"] as const,
  list: (unread: boolean) => ["notifications", "list", unread] as const,
  prefs: () => ["notifications", "prefs"] as const,
};

export function useUnreadCount() {
  return useQuery({
    queryKey: notificationKeys.count(),
    queryFn: () => api<{ count: number }>("/api/notifications/unread-count"),
  });
}

/** Newest first, 50 per page; the next page starts before the last row (its time, then its id). */
export function useNotifications(unread = false, enabled = true) {
  return useInfiniteQuery({
    queryKey: notificationKeys.list(unread),
    enabled,
    initialPageParam: null as Notification | null,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({ unread: String(unread) });
      if (pageParam) {
        params.set("before", pageParam.created_at);
        params.set("before_id", pageParam.id);
      }
      return api<Notification[]>(`/api/notifications?${params}`);
    },
    getNextPageParam: (last) => (last.length === PAGE ? last[last.length - 1] : undefined),
  });
}

/** Marking read sends no live event, so everything that counts unread mentions refreshes here: the bell and the
 * lists, the dashboard's Mention rows and the sidebar badge. */
function refreshAfterRead(client: ReturnType<typeof useQueryClient>) {
  void client.invalidateQueries({ queryKey: notificationKeys.all });
  void client.invalidateQueries({ queryKey: dashboardKeys.all });
  void client.invalidateQueries({ queryKey: dashboardKeys.count() });
}

export function useMarkRead() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api(`/api/notifications/${id}/read`, { method: "POST" }),
    onSettled: () => refreshAfterRead(client),
  });
}

export function useMarkAllRead() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => api("/api/notifications/read-all", { method: "POST" }),
    onSettled: () => refreshAfterRead(client),
  });
}

export function useNotificationPrefs() {
  return useQuery({
    queryKey: notificationKeys.prefs(),
    queryFn: () => api<NotificationPref[]>("/api/me/notification-preferences"),
  });
}

/** Saves one kind's choice; `onSettled` runs after each save, whether it worked or not. */
export function useSavePref(onSettled?: (pref: NotificationPref) => void) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (pref: NotificationPref) =>
      api<NotificationPref[]>("/api/me/notification-preferences", { method: "PUT", json: [pref] }),
    onSuccess: (prefs) => client.setQueryData(notificationKeys.prefs(), prefs),
    onSettled: (_data, _err, pref) => onSettled?.(pref),
  });
}

// mirrors app/notifications/service.py MENTION
export const MENTION_RE = /@\[([^\]\n]{1,200})\]\(user:([0-9a-f-]{36})\)/g;

/** The token the comment picker inserts; rendered as `@Name`. Brackets in a name would end the token early. */
export function mentionToken(user: { id: string; name: string }): string {
  return `@[${user.name.replace(/[[\]\n]/g, " ").slice(0, 200)}](user:${user.id})`;
}
