"use client";

import { useSyncExternalStore, type ComponentProps } from "react";

import { Button } from "@/components/ui/Button";
import { isMac, SEND_KEYSHORTCUTS, sendShortcutLabel } from "@/lib/keys";

const noChanges = () => () => undefined;
const readMac = () => isMac(navigator.userAgent);

/** A send box's send button: its label, then a keycap showing that Ctrl/⌘+Enter sends. The keycap is decorative
 * (the name stays the label; the shortcut is announced by aria-keyshortcuts) and hidden on phones. */
export function SendButton({ children, ...props }: ComponentProps<typeof Button>) {
  const mac = useSyncExternalStore(noChanges, readMac, () => false);
  return (
    <Button aria-keyshortcuts={SEND_KEYSHORTCUTS} {...props}>
      {children}
      <kbd
        aria-hidden
        className="rounded border border-current/50 px-1 py-0.5 font-mono text-[11px] leading-none font-normal tracking-normal normal-case max-md:hidden"
      >
        {sendShortcutLabel(mac)}
      </kbd>
    </Button>
  );
}
