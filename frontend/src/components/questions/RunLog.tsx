import { Badge } from "@/components/ui/Badge";
import { PROGRAM_LABEL } from "@/lib/agents";
import { type Question, SYSTEM_RETRY_CAP } from "@/lib/questions";
import type { AgentProgram } from "@/lib/types";

/** What each answering run of the current round did, oldest first; nothing before the first run ends. */
export function RunLog({ question: q }: { question: Question }) {
  if (q.run_log.length === 0) return null;
  const waiting = q.status === "queued" || q.status === "routed";
  return (
    <section aria-label="What each run did" className="card space-y-2 p-3">
      <h2 className="text-sm font-semibold">What each run did</h2>
      <ul className="space-y-2">
        {q.run_log.map((e, i) => (
          <li key={i} className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
            <span className="font-medium">{e.agent}</span>
            {e.program && <span className="text-muted-foreground">{PROGRAM_LABEL[e.program as AgentProgram] ?? e.program}</span>}
            <span className="min-w-0 flex-1 break-words">{e.text}</span>
            <Badge tone={e.counted ? "amber" : "muted"}>
              {e.counted ? "Try" : `Not a try · system retry ${e.retry} of ${SYSTEM_RETRY_CAP}`}
            </Badge>
          </li>
        ))}
      </ul>
      {waiting && q.run_log.some((e) => !e.counted) && (
        <p className="text-xs text-muted-foreground">
          Runs refused or dropped before the agent answered are sent again and don&apos;t count as a try.
        </p>
      )}
    </section>
  );
}
