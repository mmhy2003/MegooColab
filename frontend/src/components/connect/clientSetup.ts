/** The setup blocks of each tool the Connect tab covers. Without a fresh token they show a placeholder. */
export const TOKEN_PLACEHOLDER = "<your token>";

const mcpUrl = (origin: string) => `${origin}/api/mcp`;
const bearer = (token: string | undefined) => `Bearer ${token ?? TOKEN_PLACEHOLDER}`;

export function claudeCode(origin: string, token: string | undefined): string {
  return `claude mcp add --transport http megoocolab ${mcpUrl(origin)} --header "Authorization: ${bearer(token)}"`;
}

/** Codex reads the token from the environment; a long timeout lets wait_for_answer hold its call. */
export function codexConfig(origin: string): string {
  return `[mcp_servers.megoocolab]\nurl = "${mcpUrl(origin)}"\nbearer_token_env_var = "MEGOOCOLAB_TOKEN"\ntool_timeout_sec = 180`;
}

export function codexEnv(token: string | undefined): string {
  return `export MEGOOCOLAB_TOKEN="${token ?? TOKEN_PLACEHOLDER}"`;
}

export function cursorConfig(origin: string, token: string | undefined): string {
  return JSON.stringify({ mcpServers: { megoocolab: { url: mcpUrl(origin), headers: { Authorization: bearer(token) } } } }, null, 2);
}

export function vscodeConfig(origin: string, token: string | undefined): string {
  return JSON.stringify(
    { servers: { megoocolab: { type: "http", url: mcpUrl(origin), headers: { Authorization: bearer(token) } } } },
    null,
    2,
  );
}

export function ompConfig(origin: string, token: string | undefined): string {
  return JSON.stringify(
    { mcpServers: { megoocolab: { type: "http", url: mcpUrl(origin), headers: { Authorization: bearer(token) } } } },
    null,
    2,
  );
}
