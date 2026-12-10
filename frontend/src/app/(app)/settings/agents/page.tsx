"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";

import { AddAgentDialog } from "@/components/agents/AddAgentDialog";
import { AgentsTab } from "@/components/agents/AgentsTab";
import { usableRunnerTokens } from "@/components/agents/MachineField";
import { RunnerTab } from "@/components/agents/RunnerTab";
import { ConnectTab } from "@/components/connect/ConnectTab";
import { ToolsTab } from "@/components/hub/ToolsTab";
import { Button } from "@/components/ui/Button";
import { PageHeader } from "@/components/ui/PageHeader";
import { TabPanel, Tabs, useTabParam } from "@/components/ui/Tabs";
import { api } from "@/lib/api";
import { errorMessage } from "@/lib/errors";
import { hubKeys, useHubSummary } from "@/lib/hub";
import { qk } from "@/lib/queries";
import type { AccessToken, Agent, Project } from "@/lib/types";
import { usePageTitle } from "@/lib/title";

const TAB_IDS = ["agents", "tools", "runner", "connect"] as const;
type Tab = (typeof TAB_IDS)[number];

function MyAgents() {
  const client = useQueryClient();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const [tab, setTab] = useTabParam<Tab>(TAB_IDS);
  // Add agent is open, with the machine to start on (from a just-connected machine in the Runner tab)
  const [adding, setAdding] = useState<{ machine: string | null } | null>(null);
  const agents = useQuery({ queryKey: qk.agents(), queryFn: () => api<Agent[]>("/api/agents/mine") });
  const projects = useQuery({ queryKey: qk.projects(), queryFn: () => api<Project[]>("/api/projects") });
  const tokens = useQuery({ queryKey: qk.tokens(), queryFn: () => api<AccessToken[]>("/api/tokens") });
  const summary = useHubSummary();
  const refresh = () =>
    Promise.all([
      client.invalidateQueries({ queryKey: qk.agents() }),
      client.invalidateQueries({ queryKey: qk.tokens() }), // tokens list their linked agents
      client.invalidateQueries({ queryKey: hubKeys.machines() }), // machines list their agents
    ]);

  // on a phone an agent's or a machine's details take the screen, with their own Back: the page's header and tabs
  // would only repeat above them
  const detail = params.has("agent") || params.has("machine");
  return (
    <div className="space-y-4">
      <div className={detail ? "max-md:hidden" : "max-md:[&_p]:hidden"}>
        <PageHeader
          title="My agents"
          subtitle="Register the coding agents on your computer and tell each one where a project's repository lives."
          actions={<Button onClick={() => setAdding({ machine: null })}>Add agent</Button>}
        />
      </div>
      <div className={detail ? "max-md:hidden" : undefined}>
        <Tabs
          label="My agents"
          tabs={[
            { id: "agents", label: "Agents" },
            { id: "tools", label: "Tools", mark: !!summary.data?.out_of_step, markLabel: "machines out of step" },
            { id: "runner", label: "Runner" },
            { id: "connect", label: "Connect your IDE" },
          ]}
          value={tab}
          onChange={setTab}
        />
      </div>
      <TabPanel id="agents" active={tab === "agents"}>
        {agents.error && <p role="alert" className="text-sm text-pink">{errorMessage(agents.error)}</p>}
        {agents.data && (
          <AgentsTab
            agents={agents.data}
            projects={projects.data ?? []}
            tokens={tokens.data ?? []}
            hasMachines={usableRunnerTokens(tokens.data ?? []).length > 0}
            onChanged={refresh}
          />
        )}
      </TabPanel>
      <TabPanel id="tools" active={tab === "tools"}>
        <ToolsTab />
      </TabPanel>
      <TabPanel id="runner" active={tab === "runner"}>
        <RunnerTab onAddAgent={(machine) => setAdding({ machine })} />
      </TabPanel>
      <TabPanel id="connect" active={tab === "connect"}>
        <ConnectTab />
      </TabPanel>
      {adding && (
        <AddAgentDialog
          tokens={tokens.data ?? []}
          initialMachine={adding.machine}
          onClose={() => setAdding(null)}
          onCreated={async (agent) => {
            setAdding(null);
            router.push(`${pathname}?tab=agents&agent=${agent.id}`, { scroll: false });
            await refresh();
          }}
        />
      )}
    </div>
  );
}

export default function AgentsPage() {
  usePageTitle("My agents");
  return (
    <Suspense>
      <MyAgents />
    </Suspense>
  );
}
