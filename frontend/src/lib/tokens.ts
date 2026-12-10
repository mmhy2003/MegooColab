import type { AccessToken, TokenScope } from "@/lib/types";

export type McpLevel = "mcp_read" | "mcp_knowledge" | "mcp";

export const SCOPE_LABEL: Record<TokenScope, string> = { mcp_read: "Read and ask", mcp_knowledge: "Knowledge", mcp: "Full", runner: "Runner" };

/** The MCP levels, lowest first. */
export const MCP_LEVELS: McpLevel[] = ["mcp_read", "mcp_knowledge", "mcp"];

/** The MCP level a token has (highest wins), or null. */
export function mcpLevel(t: Pick<AccessToken, "scopes">): McpLevel | null {
  return [...MCP_LEVELS].reverse().find((l) => t.scopes.includes(l)) ?? null;
}

export const CONNECT_HREF = "/settings/agents?tab=connect";
