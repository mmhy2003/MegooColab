"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/Button";
import { Select } from "@/components/ui/Select";
import { api } from "@/lib/api";
import { shortDuration } from "@/lib/dashboard";
import { qk } from "@/lib/queries";
import { mcpLevel } from "@/lib/tokens";
import type { AccessToken } from "@/lib/types";

/** Step 3: reload the tokens and say when the picked one last called MCP (the endpoint stamps every call). */
export function TestConnectionStep({ createdId }: { createdId: string | null }) {
  const client = useQueryClient();
  const tokens = useQuery({ queryKey: qk.tokens(), queryFn: () => api<AccessToken[]>("/api/tokens") });
  const usable = (tokens.data ?? []).filter((t) => !t.revoked_at && mcpLevel(t) !== null);
  const [picked, setPicked] = useState<string | null>(null);
  // The token tested and when: the age is measured at the test, not on each render.
  const [tested, setTested] = useState<{ id: string; at: number } | null>(null);
  const [testing, setTesting] = useState(false);

  const fallback = usable.find((t) => t.id === createdId) ?? usable[0];
  const current = usable.find((t) => t.id === picked) ?? fallback;
  const result = tested !== null && current?.id === tested.id ? { lastUsed: current.last_used_at, at: tested.at } : null;

  return (
    <section className="card space-y-3 p-4">
      <h2 className="font-semibold">3. Test connection</h2>
      {!current ? (
        <p className="text-sm text-muted-foreground">Create a token above first.</p>
      ) : (
        <>
          <div className="flex items-end gap-2">
            <div className="flex-1">
              <Select label="Token" value={current.id} onChange={(e) => setPicked(e.target.value)}>
                {usable.map((t) => (
                  <option key={t.id} value={t.id}>{t.name}</option>
                ))}
              </Select>
            </div>
            <Button
              type="button"
              disabled={testing}
              onClick={async () => {
                setTesting(true);
                try {
                  await client.refetchQueries({ queryKey: qk.tokens() });
                  setTested({ id: current.id, at: Date.now() });
                } finally {
                  setTesting(false);
                }
              }}
            >
              Test connection
            </Button>
          </div>
          {result && (
            <p role="status" className="text-sm">
              {result.lastUsed === null
                ? "No call from this token yet. Add it to your tool, ask your agent to call whoami, then test again."
                : `Connected: this token last called MegooColab ${shortDuration(result.at - Date.parse(result.lastUsed))} ago.`}
            </p>
          )}
        </>
      )}
    </section>
  );
}
