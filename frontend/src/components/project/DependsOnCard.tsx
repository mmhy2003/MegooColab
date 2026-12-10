"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/Button";
import { Select } from "@/components/ui/Select";
import { api } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { qk } from "@/lib/queries";
import { useQuestionTargets } from "@/lib/questions";
import type { Project } from "@/lib/types";

type Dependency = Project["depends_on"][number];

/** The projects whose code or API this one uses, picked from every project that can be asked. */
export function DependsOnCard({ project, canEdit }: { project: Project; canEdit: boolean }) {
  const client = useQueryClient();
  const targets = useQuestionTargets();
  const [list, setList] = useState<Dependency[]>(project.depends_on);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const listed = new Set(list.map((d) => d.id));
  const choices = (targets.data ?? []).filter((t) => t.id !== project.id && !listed.has(t.id));

  const save = async () => {
    try {
      await api(`/api/projects/${project.key}`, { method: "PATCH", json: { depends_on_ids: list.map((d) => d.id) } });
      await client.invalidateQueries({ queryKey: qk.project(project.key) });
      setMsg({ ok: true, text: "Saved." });
    } catch (err) {
      setMsg({ ok: false, text: errorMessage(err) });
    }
  };

  return (
    <section aria-labelledby="depends-on-title" className="card max-w-xl space-y-3 p-4">
      <div>
        <h2 id="depends-on-title" className="text-xs tracking-wider text-muted-foreground uppercase">Depends on</h2>
        <p className="text-sm text-muted-foreground">
          Projects whose code or API this project uses. IDE agents and project_brief read this list.
        </p>
      </div>
      {list.length === 0 ? (
        <p className="text-sm">No projects yet.</p>
      ) : (
        <ul className="flex flex-wrap gap-2">
          {list.map((d) => (
            <li key={d.id} className="inline-flex items-center gap-1.5 rounded border border-line bg-surface-2 px-2 py-0.5 text-sm">
              <span className="font-mono">{d.key}</span>
              <span className="text-muted-foreground">{d.name}</span>
              {canEdit && (
                <button
                  type="button"
                  aria-label={`Remove ${d.key}`}
                  className="text-muted-foreground hover:text-pink"
                  onClick={() => setList(list.filter((x) => x.id !== d.id))}
                >
                  ×
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {canEdit && (
        <>
          <Select
            label="Add a project"
            value=""
            onChange={(e) => {
              const picked = choices.find((t) => t.id === e.target.value);
              if (picked) setList([...list, picked]);
            }}
          >
            <option value="">Choose a project…</option>
            {choices.map((t) => (
              <option key={t.id} value={t.id}>{`${t.key} · ${t.name}`}</option>
            ))}
          </Select>
          {msg && <p role="status" className={`text-sm ${msg.ok ? "text-green-ink" : "text-pink"}`}>{msg.text}</p>}
          <Button type="button" onClick={() => void save()}>Save</Button>
        </>
      )}
    </section>
  );
}
