"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Input";
import { Select } from "@/components/ui/Select";
import { api } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { qk } from "@/lib/queries";
import type { Project } from "@/lib/types";
import type { ProjectAgent } from "@/lib/types";
import {
  AUTO_START_HELP,
  AUTO_START_LABEL,
  AUTO_START_LIMIT_LABEL,
  AUTO_START_NEEDS_SPRINTS,
  autoStartBy,
  autoStartNote,
  autoStartSummary,
  DOCS_HELP,
  FINISHING_HELP,
  FINISHING_LABEL,
  OWN_AGENT_REVIEWS,
  PR_REVIEW_FORCES_PR,
  PR_REVIEW_HELP,
  PR_REVIEW_LABEL,
  RECORD_BASELINE_HELP,
  RECORD_BASELINE_LABEL,
  SEND_BACK_HELP,
  TOLERATE_KNOWN_HELP,
  type PrReview,
} from "@/lib/workflow";

const FINISHING: Project["finishing_option"][] = ["pull_request", "merge_local", "keep_branch"];
const PR_REVIEWS: PrReview[] = ["none", "human", "agent"];
const DOCS_LABEL = "Also commit design and plan to the repo";
const SEND_BACK_LABEL = "Send the task back when changes are requested on its pull request";
const TOLERATE_KNOWN_LABEL = "Finish when the only failing tests are known ones";

const yesNo = (on: boolean) => (on ? "On" : "Off");

export function WorkflowSettings({ project, canEdit }: { project: Project; canEdit: boolean }) {
  const client = useQueryClient();
  const [form, setForm] = useState({
    finishing_option: project.finishing_option,
    pr_review: project.pr_review as PrReview,
    pr_reviewer_agent_id: project.pr_reviewer_agent_id ?? null,
    commit_docs_to_repo: project.commit_docs_to_repo,
    send_back_on_changes_requested: project.send_back_on_changes_requested,
    tolerate_known_test_failures: project.tolerate_known_test_failures,
    record_test_baseline: project.record_test_baseline,
    auto_start_next: project.auto_start_next,
    auto_start_limit: project.auto_start_limit,
  });
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  // the agents that could review: only asked for once Agent is chosen
  const agents = useQuery({
    queryKey: qk.projectAgents(project.key),
    queryFn: () => api<ProjectAgent[]>(`/api/projects/${project.key}/agents`),
    enabled: canEdit && form.pr_review === "agent",
  });

  const note = autoStartNote(form.finishing_option, form.pr_review);

  if (!canEdit) {
    return (
      <section aria-label="Workflow" className="card max-w-xl space-y-3 p-4 text-sm">
        <div>
          <div className="text-xs tracking-wider text-muted-foreground uppercase">Default finishing option</div>
          <div>{FINISHING_LABEL[project.finishing_option]}</div>
          <p className="text-xs text-muted-foreground">{FINISHING_HELP[project.finishing_option]}</p>
        </div>
        <div>
          <div className="text-xs tracking-wider text-muted-foreground uppercase">Pull request review</div>
          <div>{PR_REVIEW_LABEL[project.pr_review as PrReview]}</div>
          <p className="text-xs text-muted-foreground">{PR_REVIEW_HELP[project.pr_review as PrReview]}</p>
        </div>
        <div>
          <div className="text-xs tracking-wider text-muted-foreground uppercase">{AUTO_START_LABEL}</div>
          <div>{autoStartSummary(project.auto_start_next, project.auto_start_limit)}</div>
          <p className="text-xs text-muted-foreground">{AUTO_START_HELP}</p>
        </div>
        <div>
          <div className="text-xs tracking-wider text-muted-foreground uppercase">{SEND_BACK_LABEL}</div>
          <div>{yesNo(project.send_back_on_changes_requested)}</div>
          <p className="text-xs text-muted-foreground">{SEND_BACK_HELP}</p>
        </div>
        <div>
          <div className="text-xs tracking-wider text-muted-foreground uppercase">{TOLERATE_KNOWN_LABEL}</div>
          <div>{yesNo(project.tolerate_known_test_failures)}</div>
          <p className="text-xs text-muted-foreground">{TOLERATE_KNOWN_HELP}</p>
        </div>
        <div>
          <div className="text-xs tracking-wider text-muted-foreground uppercase">{RECORD_BASELINE_LABEL}</div>
          <div>{yesNo(project.record_test_baseline)}</div>
          <p className="text-xs text-muted-foreground">{RECORD_BASELINE_HELP}</p>
        </div>
        <div>
          <div className="text-xs tracking-wider text-muted-foreground uppercase">{DOCS_LABEL}</div>
          <div>{yesNo(project.commit_docs_to_repo)}</div>
          <p className="text-xs text-muted-foreground">{DOCS_HELP}</p>
        </div>
        <p className="text-xs text-muted-foreground">
          {project.status === "active" ? "Only managers can change these." : "Read-only while the project is closed."}
        </p>
      </section>
    );
  }
  return (
    <form
      aria-label="Workflow"
      className="card max-w-xl space-y-4 p-4"
      onSubmit={async (e) => {
        e.preventDefault();
        try {
          await api(`/api/projects/${project.key}`, { method: "PATCH", json: form });
          await client.invalidateQueries({ queryKey: qk.project(project.key) });
          setMsg({ ok: true, text: "Saved." });
        } catch (err) {
          setMsg({ ok: false, text: errorMessage(err) });
        }
      }}
    >
      <Select
        label="Default finishing option"
        value={form.finishing_option}
        onChange={(e) => setForm({ ...form, finishing_option: e.target.value as Project["finishing_option"] })}
      >
        {FINISHING.map((f) => (
          <option key={f} value={f}>
            {FINISHING_LABEL[f]}
          </option>
        ))}
      </Select>
      {/* what the chosen option does: it follows the choice */}
      <p className="-mt-2 text-xs text-muted-foreground">{FINISHING_HELP[form.finishing_option]}</p>
      <div className="space-y-1">
        <Select
          label="Pull request review"
          value={form.pr_review}
          onChange={(e) => setForm({ ...form, pr_review: e.target.value as PrReview })}
        >
          {PR_REVIEWS.map((r) => (
            <option key={r} value={r}>
              {PR_REVIEW_LABEL[r]}
            </option>
          ))}
        </Select>
        <p className="text-xs text-muted-foreground">{PR_REVIEW_HELP[form.pr_review]}</p>
        {form.pr_review !== "none" && <p className="text-xs text-muted-foreground">{PR_REVIEW_FORCES_PR}</p>}
      </div>
      {form.pr_review === "agent" && (
        <Select
          label="Reviewer"
          value={form.pr_reviewer_agent_id ?? ""}
          onChange={(e) => setForm({ ...form, pr_reviewer_agent_id: e.target.value || null })}
        >
          <option value="">{OWN_AGENT_REVIEWS}</option>
          {(agents.data ?? []).map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
            </option>
          ))}
        </Select>
      )}
      <div className="space-y-2">
        <div>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={form.auto_start_next}
              disabled={!project.sprints_enabled}
              onChange={(e) => setForm({ ...form, auto_start_next: e.target.checked })}
            />
            {AUTO_START_LABEL}
          </label>
          <p className="ml-6 text-xs text-muted-foreground">{AUTO_START_HELP}</p>
          {!project.sprints_enabled && <p className="ml-6 text-xs text-muted-foreground">{AUTO_START_NEEDS_SPRINTS}</p>}
        </div>
        {form.auto_start_next && (
          <div className="ml-6 space-y-1">
            <Input
              type="number"
              min={1}
              max={10}
              label={AUTO_START_LIMIT_LABEL}
              value={form.auto_start_limit}
              onChange={(e) => setForm({ ...form, auto_start_limit: Number(e.target.value) })}
            />
            {note && <p className={`text-xs ${note.warn ? "text-amber" : "text-muted-foreground"}`}>{note.text}</p>}
            {project.auto_start_next && project.auto_start_by_name && (
              <p className="text-xs text-muted-foreground">{autoStartBy(project.auto_start_by_name)}</p>
            )}
          </div>
        )}
      </div>
      <div>
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={form.send_back_on_changes_requested}
            onChange={(e) => setForm({ ...form, send_back_on_changes_requested: e.target.checked })}
          />
          {SEND_BACK_LABEL}
        </label>
        <p className="ml-6 text-xs text-muted-foreground">{SEND_BACK_HELP}</p>
      </div>
      <div>
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={form.tolerate_known_test_failures}
            onChange={(e) => setForm({ ...form, tolerate_known_test_failures: e.target.checked })}
          />
          {TOLERATE_KNOWN_LABEL}
        </label>
        <p className="ml-6 text-xs text-muted-foreground">{TOLERATE_KNOWN_HELP}</p>
      </div>
      <div>
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={form.record_test_baseline}
            onChange={(e) => setForm({ ...form, record_test_baseline: e.target.checked })}
          />
          {RECORD_BASELINE_LABEL}
        </label>
        <p className="ml-6 text-xs text-muted-foreground">{RECORD_BASELINE_HELP}</p>
      </div>
      <div>
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={form.commit_docs_to_repo}
            onChange={(e) => setForm({ ...form, commit_docs_to_repo: e.target.checked })}
          />
          {DOCS_LABEL}
        </label>
        <p className="ml-6 text-xs text-muted-foreground">{DOCS_HELP}</p>
      </div>
      {msg && (
        <p role="status" className={`text-sm ${msg.ok ? "text-green-ink" : "text-pink"}`}>
          {msg.text}
        </p>
      )}
      <Button type="submit">Save</Button>
    </form>
  );
}
