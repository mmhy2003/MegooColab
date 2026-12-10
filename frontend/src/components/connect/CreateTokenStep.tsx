"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/Button";
import { CopyField } from "@/components/ui/CopyField";
import { Input } from "@/components/ui/Input";
import { Select } from "@/components/ui/Select";
import { api } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { qk } from "@/lib/queries";
import type { McpLevel } from "@/lib/tokens";
import type { AccessToken, CreatedToken } from "@/lib/types";

const LEVELS: { value: McpLevel; label: string }[] = [
  { value: "mcp_read", label: "Read and ask (recommended for IDEs)" },
  { value: "mcp_knowledge", label: "Knowledge (also writes the Knowledge Base)" },
];

const EXPIRY = [
  { value: "", label: "Never" },
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "365", label: "365 days" },
];

/** Step 1: create an IDE token. Its secret is shown once and handed up, never stored. */
export function CreateTokenStep({
  secret,
  onCreated,
}: {
  secret: string | null;
  onCreated: (secret: string, token: AccessToken) => void;
}) {
  const client = useQueryClient();
  const [level, setLevel] = useState<McpLevel>("mcp_read");
  const [name, setName] = useState("My IDE");
  const [expiry, setExpiry] = useState("");
  const [error, setError] = useState<string | null>(null);

  const create = useMutation({
    mutationFn: () =>
      api<CreatedToken>("/api/tokens", {
        method: "POST",
        json: { name: name.trim(), scopes: [level], expires_in_days: expiry ? Number(expiry) : null },
      }),
    onSuccess: async (res) => {
      onCreated(res.secret, res.token);
      await client.invalidateQueries({ queryKey: qk.tokens() });
    },
    onError: (err) => setError(errorMessage(err)),
  });

  return (
    <section className="card space-y-3 p-4">
      <h2 className="font-semibold">1. Create a token</h2>
      {secret ? (
        <div className="space-y-2">
          <CopyField label="Your token" value={secret} />
          <p role="alert" className="text-sm text-pink">You won&apos;t see this token again.</p>
        </div>
      ) : (
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            setError(null);
            create.mutate();
          }}
        >
          <fieldset className="space-y-1">
            <legend className="text-xs tracking-wider text-muted-foreground uppercase">Access</legend>
            {LEVELS.map((l) => (
              <label key={l.value} className="flex items-center gap-2 text-sm">
                <input type="radio" name="connect-level" checked={level === l.value} onChange={() => setLevel(l.value)} />
                {l.label}
              </label>
            ))}
          </fieldset>
          <Input label="Name" value={name} onChange={(e) => setName(e.target.value)} required maxLength={100} />
          <Select label="Expires" value={expiry} onChange={(e) => setExpiry(e.target.value)}>
            {EXPIRY.map((o) => (
              <option key={o.value} value={o.value}>{o.label}</option>
            ))}
          </Select>
          {error && <p role="alert" className="text-sm text-pink">{error}</p>}
          <div className="flex justify-end">
            <Button type="submit" disabled={create.isPending || !name.trim()}>Create token</Button>
          </div>
        </form>
      )}
    </section>
  );
}
