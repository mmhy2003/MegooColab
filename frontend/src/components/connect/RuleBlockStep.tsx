"use client";

import { useState } from "react";

import { Snippet } from "@/components/agents/Snippet";
import { ruleBlock, type Strictness } from "@/components/connect/ruleBlock";
import { Select } from "@/components/ui/Select";
import { useKbSpaces } from "@/lib/kb";
import { useProjects } from "@/lib/project";
import { useQuestionTargets } from "@/lib/questions";

const STRICTNESS: { value: Strictness; label: string }[] = [
  { value: "always", label: "Always check MegooColab first" },
  { value: "when_needed", label: "Check when needed" },
];

/** Step 4: the rule block for a project, built here from data the page already has. */
export function RuleBlockStep() {
  const projects = useProjects();
  const spaces = useKbSpaces();
  const targets = useQuestionTargets();
  const [picked, setPicked] = useState<string | null>(null);
  const [strictness, setStrictness] = useState<Strictness>("always");

  const list = projects.data ?? [];
  const project = list.find((p) => p.key === picked) ?? list[0];
  // The targets are the projects that aren't archived: an archived dependency stays out of the block.
  const live = new Set((targets.data ?? []).map((t) => t.key));

  return (
    <section className="card space-y-3 p-4">
      <h2 className="font-semibold">4. Make it a rule for your team</h2>
      {!project ? (
        projects.isSuccess && <p className="text-sm text-muted-foreground">You have no projects yet.</p>
      ) : (
        <>
          <Select label="Project" value={project.key} onChange={(e) => setPicked(e.target.value)}>
            {list.map((p) => (
              <option key={p.key} value={p.key}>{p.key} — {p.name}</option>
            ))}
          </Select>
          <fieldset className="space-y-1">
            <legend className="text-xs tracking-wider text-muted-foreground uppercase">Strictness</legend>
            {STRICTNESS.map((s) => (
              <label key={s.value} className="flex items-center gap-2 text-sm">
                <input
                  type="radio"
                  name="connect-strictness"
                  checked={strictness === s.value}
                  onChange={() => setStrictness(s.value)}
                />
                {s.label}
              </label>
            ))}
          </fieldset>
          <Snippet
            label="Rule block"
            value={ruleBlock({
              key: project.key,
              name: project.name,
              space: spaces.data?.find((s) => s.project_id === project.id)?.name ?? null,
              dependsOn: project.depends_on.filter((d) => live.has(d.key)),
              strictness,
            })}
          />
          <p className="text-xs text-muted-foreground">
            Paste it into CLAUDE.md, AGENTS.md or .cursor/rules. This file makes it a firm rule for the whole team; the
            server&apos;s own instructions are only a default.
          </p>
        </>
      )}
    </section>
  );
}
