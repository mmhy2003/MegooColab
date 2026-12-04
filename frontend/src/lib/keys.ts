import type { KeyboardEvent } from "react";

/** Ctrl+Enter or ⌘+Enter: sends what a send box holds. Both work on every platform. */
export function isSendShortcut(e: { key: string; ctrlKey: boolean; metaKey: boolean }): boolean {
  return e.key === "Enter" && (e.ctrlKey || e.metaKey);
}

/** The header search button's check: a Mac, an iPhone or an iPad. */
export function isMac(userAgent: string): boolean {
  return /Mac|iPhone|iPad/.test(userAgent);
}

/** What the send button's keycap reads. */
export function sendShortcutLabel(mac: boolean): string {
  return mac ? "⌘ ↵" : "Ctrl ↵";
}

/** For a send button's `aria-keyshortcuts`. */
export const SEND_KEYSHORTCUTS = "Control+Enter Meta+Enter";

/** A textarea's onKeyDown inside a <form>: the send shortcut submits the form, as its send button would. */
export function submitOnSendShortcut(e: KeyboardEvent<HTMLTextAreaElement>) {
  if (!isSendShortcut(e)) return;
  e.preventDefault();
  e.currentTarget.form?.requestSubmit();
}
