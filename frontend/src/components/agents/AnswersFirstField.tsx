"use client";

import { useEffect, useId, useState } from "react";

export const ANSWERS_FIRST_HELP =
  "Questions from other projects go to this agent first. If it's offline or busy, another agent answers.";

/** An agent's "Answers questions first", saved as soon as it is ticked or unticked. onSave resolves to whether
 * the save worked; the tick always shows the stored value. */
export function AnswersFirstField({ value, onSave }: { value: boolean; onSave: (next: boolean) => Promise<boolean> }) {
  const helpId = useId();
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    if (!saved) return;
    const timer = setTimeout(() => setSaved(false), 1500);
    return () => clearTimeout(timer);
  }, [saved]);
  return (
    <div className="space-y-1">
      <p className="text-xs tracking-wider text-muted-foreground uppercase">Questions</p>
      <div className="flex items-center gap-2">
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={value}
            disabled={saving}
            aria-describedby={helpId}
            onChange={async (e) => {
              const next = e.target.checked;
              setSaved(false);
              setSaving(true);
              const ok = await onSave(next);
              setSaving(false);
              setSaved(ok);
            }}
          />
          Answers questions first
        </label>
        {saved && (
          <span role="status" className="text-xs text-green-ink">
            Saved
          </span>
        )}
      </div>
      <p id={helpId} className="text-xs text-muted-foreground">
        {ANSWERS_FIRST_HELP}
      </p>
    </div>
  );
}
