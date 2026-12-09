"use client";

import { useQueryClient } from "@tanstack/react-query";
import { ChevronDown } from "lucide-react";
import { useState } from "react";

import { AgentStatusDot } from "@/components/agents/AgentStatusDot";
import { Command, CommandGroup, CommandItem, CommandList } from "@/components/shadcn/command";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/shadcn/popover";
import { buttonClass } from "@/components/ui/Button";
import { api } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { questionKeys, RESEND_LIMIT, TRY_OUTCOME_TEXT, useQuestionAgents } from "@/lib/questions";

const LINK = "text-cyan-ink underline disabled:opacity-60";

/**
 * Send a question that went to a person back to the asked project's agents: "Try again" (the same routing) or
 * "Ask a specific agent" (a picker of the project's agents, with their state and how their try ended). As buttons on
 * the question page, or as text links in the asking task's notice.
 */
export function ResendActions({
  questionId,
  targetKey,
  status,
  canRetry,
  canAssign,
  resendsLeft,
  variant,
  onChanged,
}: {
  questionId: string;
  targetKey: string;
  status: string;
  canRetry: boolean;
  canAssign: boolean;
  resendsLeft: number;
  variant: "buttons" | "links";
  /** after a re-send (also a failed one: the state may have moved on) */
  onChanged?: () => void | Promise<unknown>;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const agents = useQuestionAgents(questionId, open);
  const showRetry = canRetry && status === "needs_human";
  if (!showRetry && !canAssign) return null;

  const none = resendsLeft <= 0;
  const actionClass = variant === "links" ? LINK : buttonClass("ghost");

  const act = async (url: string, json?: unknown) => {
    setError(null);
    setBusy(true);
    try {
      await api(url, { method: "POST", json });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
      setOpen(false);
      await queryClient.invalidateQueries({ queryKey: questionKeys.all });
      await onChanged?.();
    }
  };
  const assign = (agentId: string | null) => void act(`/api/questions/${questionId}/assign`, { agent_id: agentId });

  return (
    <div className="space-y-1">
      <div className={`flex flex-wrap items-center ${variant === "links" ? "gap-3 text-xs" : "gap-2"}`}>
        {showRetry && (
          <button
            type="button"
            className={actionClass}
            disabled={busy || none}
            onClick={() => void act(`/api/questions/${questionId}/retry`)}
          >
            Try again
          </button>
        )}
        {canAssign && (
          <Popover open={open} onOpenChange={setOpen}>
            <PopoverTrigger asChild>
              <button
                type="button"
                // eslint-disable-next-line jsx-a11y/role-has-required-aria-props -- PopoverTrigger adds aria-controls
                role="combobox"
                aria-label="Ask a specific agent"
                aria-expanded={open}
                disabled={busy || none}
                className={`${actionClass} inline-flex items-center gap-1`}
              >
                Ask a specific agent
                <ChevronDown size={12} aria-hidden />
              </button>
            </PopoverTrigger>
            <PopoverContent
              align="start"
              collisionPadding={8}
              className="w-72 p-0"
              // Escape closes the picker only, not a drawer or dialog around it
              onEscapeKeyDown={(e) => open && e.stopPropagation()}
            >
              <Command>
                <CommandList>
                  <CommandGroup>
                    <CommandItem value={`Any agent of ${targetKey}`} onSelect={() => assign(null)}>
                      {`Any agent of ${targetKey}`}
                    </CommandItem>
                    {(agents.data ?? []).map((a) => (
                      <CommandItem
                        key={a.id}
                        value={`${a.name} agent:${a.id}`}
                        disabled={a.waiting_for}
                        onSelect={() => assign(a.id)}
                        className="flex items-center gap-2"
                      >
                        <span className="min-w-0 truncate">{a.name}</span>
                        <AgentStatusDot status={a.state === "free" ? "online" : a.state} />
                        {a.tried && <span className="text-xs text-muted-foreground">{TRY_OUTCOME_TEXT[a.tried]}</span>}
                        {a.waiting_for && <span className="ml-auto text-xs text-muted-foreground">waiting for it</span>}
                      </CommandItem>
                    ))}
                  </CommandGroup>
                  {agents.isPending && <p className="px-2 py-1.5 text-xs text-muted-foreground">Loading agents…</p>}
                  {agents.isError && <p className="px-2 py-1.5 text-xs text-pink">{errorMessage(agents.error)}</p>}
                </CommandList>
              </Command>
            </PopoverContent>
          </Popover>
        )}
        {!none && <span className="text-xs text-muted-foreground">{`${resendsLeft} of ${RESEND_LIMIT} re-sends left`}</span>}
      </div>
      {none && <p className="text-xs text-muted-foreground">No re-sends left. Answer it yourself or withdraw it.</p>}
      {error && <p role="alert" className="text-xs text-pink">{error}</p>}
    </div>
  );
}
