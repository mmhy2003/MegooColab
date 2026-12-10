"use client";

import { KeyRound } from "lucide-react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { CopyField } from "@/components/ui/CopyField";
import { Dialog } from "@/components/ui/Dialog";
import { Input } from "@/components/ui/Input";
import { PageHeader } from "@/components/ui/PageHeader";
import { Select } from "@/components/ui/Select";
import { api } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { qk } from "@/lib/queries";
import { CONNECT_HREF, MCP_LEVELS, SCOPE_LABEL, type McpLevel } from "@/lib/tokens";
import type { AccessToken, CreatedToken, TokenScope } from "@/lib/types";
import { useConfirm } from "@/components/ui/ConfirmDialog";
import { ScrollX } from "@/components/ui/ScrollX";
import { usePageTitle } from "@/lib/title";

const EXPIRY = [
  { value: "", label: "Never" },
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "365", label: "365 days" },
];

/** Revoking a runner token unlinks the agents linked to it. */
const unlinkWarning = (n: number) =>
  n === 0 ? "" : ` ${n} linked agent${n === 1 ? "" : "s"} will be unlinked and stay offline until you link them again.`;

const when = (iso: string | null, empty: string) => (iso ? new Date(iso).toLocaleDateString() : empty);

function CreateTokenDialog({ onClose }: { onClose: () => void }) {
  const client = useQueryClient();
  const [name, setName] = useState("");
  const [level, setLevel] = useState<McpLevel | null>("mcp");
  const [runner, setRunner] = useState(false);
  const [expiry, setExpiry] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const scopes: TokenScope[] = [...(level ? [level] : []), ...(runner ? (["runner"] as const) : [])];

  const create = useMutation({
    mutationFn: () =>
      api<CreatedToken>("/api/tokens", {
        method: "POST",
        json: { name: name.trim(), scopes, expires_in_days: expiry ? Number(expiry) : null },
      }),
    onSuccess: async (res) => {
      setSecret(res.secret);
      await client.invalidateQueries({ queryKey: qk.tokens() });
    },
    onError: (err) => setError(errorMessage(err)),
  });

  return (
    <Dialog open title={secret ? "Token created" : "New access token"} onClose={onClose}>
      {secret ? (
        <div className="space-y-3">
          <CopyField label="Your token" value={secret} />
          <p role="alert" className="text-sm text-pink">You won&apos;t see this token again.</p>
          <div className="flex justify-end">
            <Button onClick={onClose}>Done</Button>
          </div>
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
          <Input label="Name" value={name} onChange={(e) => setName(e.target.value)} placeholder="Laptop runner" required maxLength={100} />
          <fieldset className="space-y-1">
            <legend className="text-xs tracking-wider text-muted-foreground uppercase">MCP access</legend>
            {[null, ...MCP_LEVELS].map((l) => (
              <label key={l ?? "none"} className="flex items-center gap-2 text-sm">
                <input type="radio" name="mcp-level" checked={level === l} onChange={() => setLevel(l)} />
                {l ? SCOPE_LABEL[l] : "None"}
              </label>
            ))}
          </fieldset>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={runner} onChange={(e) => setRunner(e.target.checked)} />
            {SCOPE_LABEL.runner}
          </label>
          <Select label="Expires" value={expiry} onChange={(e) => setExpiry(e.target.value)}>
            {EXPIRY.map((o) => (
              <option key={o.value} value={o.value}>{o.label}</option>
            ))}
          </Select>
          {error && <p role="alert" className="text-sm text-pink">{error}</p>}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={onClose}>Cancel</Button>
            <Button type="submit" disabled={create.isPending || !name.trim() || scopes.length === 0}>Create token</Button>
          </div>
        </form>
      )}
    </Dialog>
  );
}

export default function TokensPage() {
  usePageTitle("Access tokens");
  const { ask, dialog } = useConfirm();
  const client = useQueryClient();
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const tokens = useQuery({ queryKey: qk.tokens(), queryFn: () => api<AccessToken[]>("/api/tokens") });
  const active = tokens.data?.filter((t) => !t.revoked_at) ?? [];

  return (
    <>
      <div className="space-y-8">
        <div>
          <PageHeader
            title="Access tokens"
            subtitle="Tokens let your runner and coding tools act as you. Treat them like passwords."
            actions={<Button onClick={() => setCreating(true)}>New token</Button>}
          />
          {error && <p role="alert" className="mb-2 text-sm text-pink">{error}</p>}
          <ScrollX className="card">
            <table className="w-full text-left text-sm">
              <thead className="text-xs tracking-wider text-muted-foreground uppercase">
                <tr className="border-b border-line">
                  <th className="px-3 py-2 font-normal">Name</th>
                  <th className="px-3 py-2 font-normal">Token</th>
                  <th className="px-3 py-2 font-normal">Scopes</th>
                  <th className="px-3 py-2 font-normal">Agents</th>
                  <th className="px-3 py-2 font-normal">Last used</th>
                  <th className="px-3 py-2 font-normal">Expires</th>
                  <th className="px-3 py-2" />
                </tr>
              </thead>
              <tbody>
                {active.map((t) => (
                  <tr key={t.id} className="border-b border-line last:border-0">
                    <td className="px-3 py-2">{t.name}</td>
                    <td className="px-3 py-2 font-mono text-xs text-muted-foreground">{t.prefix}…</td>
                    <td className="px-3 py-2">
                      <span className="flex gap-1">
                        {t.scopes.map((s) => (
                          <Badge key={s}>{SCOPE_LABEL[s]}</Badge>
                        ))}
                      </span>
                    </td>
                    <td className="px-3 py-2 text-muted-foreground">
                      {t.agents.length ? t.agents.map((a) => a.name).join(", ") : "—"}
                    </td>
                    <td className="px-3 py-2 text-muted-foreground">{when(t.last_used_at, "Never")}</td>
                    <td className="px-3 py-2 text-muted-foreground">{when(t.expires_at, "Never")}</td>
                    <td className="px-3 py-2 text-right">
                      <Button
                        variant="danger"
                        aria-label={`Revoke ${t.name}`}
                        onClick={async () => {
                          if (!(await ask({ tone: "danger", icon: KeyRound, title: `Revoke ${t.name}?`, text: `Anything using it stops working.${unlinkWarning(t.agents.length)}`, ok: "Revoke" }))) return;
                          try {
                            await api(`/api/tokens/${t.id}`, { method: "DELETE" });
                            await client.invalidateQueries({ queryKey: qk.tokens() });
                          } catch (err) {
                            setError(errorMessage(err));
                          }
                        }}
                      >
                        Revoke
                      </Button>
                    </td>
                  </tr>
                ))}
                {tokens.data && active.length === 0 && (
                  <tr><td colSpan={7} className="px-3 py-6 text-center text-muted-foreground">No tokens yet.</td></tr>
                )}
              </tbody>
            </table>
          </ScrollX>
        </div>
        <p className="text-sm text-muted-foreground">
          To connect Claude Code, Codex, Cursor or VS Code, use{" "}
          <Link href={CONNECT_HREF} className="text-cyan-ink underline">Connect your IDE</Link>.
        </p>
        {creating && <CreateTokenDialog onClose={() => setCreating(false)} />}
      </div>
      {dialog}
    </>
  );
}
