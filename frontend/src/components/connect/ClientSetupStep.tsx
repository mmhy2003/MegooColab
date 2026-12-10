"use client";

import { useState } from "react";

import { Snippet } from "@/components/agents/Snippet";
import { claudeCode, codexConfig, codexEnv, cursorConfig, ompConfig, vscodeConfig } from "@/components/connect/clientSetup";
import { TabPanel, Tabs } from "@/components/ui/Tabs";

const TOOLS = [
  { id: "claude", label: "Claude Code" },
  { id: "codex", label: "Codex" },
  { id: "cursor", label: "Cursor" },
  { id: "vscode", label: "VS Code" },
  { id: "omp", label: "OMP" },
] as const;
type Tool = (typeof TOOLS)[number]["id"];

const Help = ({ children }: { children: React.ReactNode }) => <p className="text-xs text-muted-foreground">{children}</p>;

/** Step 2: each tool's setup, with this instance's address and the fresh token (or a placeholder). */
export function ClientSetupStep({ secret }: { secret: string | null }) {
  const [tool, setTool] = useState<Tool>("claude");
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  const token = secret ?? undefined;
  return (
    <section className="card space-y-3 p-4">
      <h2 className="font-semibold">2. Add MegooColab to your tool</h2>
      <Tabs label="Tool" tabs={TOOLS} value={tool} onChange={setTool} />
      <TabPanel id="claude" active={tool === "claude"}>
        <Snippet label="Claude Code command" value={claudeCode(origin, token)} />
      </TabPanel>
      <TabPanel id="codex" active={tool === "codex"}>
        <div className="space-y-3">
          <Snippet label="Codex config" value={codexConfig(origin)} />
          <Snippet label="Codex token" value={codexEnv(token)} />
          <Help>
            Add the block to <code>~/.codex/config.toml</code>, and the export line to your shell profile.
          </Help>
        </div>
      </TabPanel>
      <TabPanel id="cursor" active={tool === "cursor"}>
        <div className="space-y-1">
          <Snippet label="Cursor config" value={cursorConfig(origin, token)} />
          <Help>
            Add this to <code>~/.cursor/mcp.json</code> (merge it into <code>mcpServers</code> if the file exists).
          </Help>
        </div>
      </TabPanel>
      <TabPanel id="vscode" active={tool === "vscode"}>
        <div className="space-y-1">
          <Snippet label="VS Code config" value={vscodeConfig(origin, token)} />
          <Help>
            Run &ldquo;MCP: Open User Configuration&rdquo; and merge this into <code>servers</code>. Don&apos;t put it in a
            workspace <code>.vscode/mcp.json</code> you commit.
          </Help>
        </div>
      </TabPanel>
      <TabPanel id="omp" active={tool === "omp"}>
        <div className="space-y-1">
          <Snippet label="OMP config" value={ompConfig(origin, token)} />
          <Help>
            Add this to <code>~/.omp/agent/mcp.json</code> (merge it into <code>mcpServers</code> if the file exists).
          </Help>
        </div>
      </TabPanel>
    </section>
  );
}
