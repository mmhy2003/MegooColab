import { describe, expect, it } from "vitest";

import {
  TOKEN_PLACEHOLDER,
  claudeCode,
  codexConfig,
  codexEnv,
  cursorConfig,
  ompConfig,
  vscodeConfig,
} from "@/components/connect/clientSetup";

const ORIGIN = "https://colab.example.com";
const URL = `${ORIGIN}/api/mcp`;

describe("clientSetup", () => {
  it("builds the Claude Code command with the token, or the placeholder", () => {
    expect(claudeCode(ORIGIN, "mgc_x")).toBe(
      `claude mcp add --transport http megoocolab ${URL} --header "Authorization: Bearer mgc_x"`,
    );
    expect(claudeCode(ORIGIN, undefined)).toContain(`Bearer ${TOKEN_PLACEHOLDER}"`);
    expect(TOKEN_PLACEHOLDER).toBe("<your token>");
  });

  it("builds the Codex config with an env var and a long tool timeout", () => {
    expect(codexConfig(ORIGIN)).toBe(
      `[mcp_servers.megoocolab]\nurl = "${URL}"\nbearer_token_env_var = "MEGOOCOLAB_TOKEN"\ntool_timeout_sec = 180`,
    );
    expect(codexEnv("mgc_x")).toBe('export MEGOOCOLAB_TOKEN="mgc_x"');
    expect(codexEnv(undefined)).toBe(`export MEGOOCOLAB_TOKEN="${TOKEN_PLACEHOLDER}"`);
  });

  it("builds the Cursor config", () => {
    expect(JSON.parse(cursorConfig(ORIGIN, "mgc_x"))).toEqual({
      mcpServers: { megoocolab: { url: URL, headers: { Authorization: "Bearer mgc_x" } } },
    });
    expect(JSON.parse(cursorConfig(ORIGIN, undefined)).mcpServers.megoocolab.headers.Authorization).toBe(
      `Bearer ${TOKEN_PLACEHOLDER}`,
    );
  });

  it("builds the VS Code config", () => {
    expect(JSON.parse(vscodeConfig(ORIGIN, "mgc_x"))).toEqual({
      servers: { megoocolab: { type: "http", url: URL, headers: { Authorization: "Bearer mgc_x" } } },
    });
    expect(JSON.parse(vscodeConfig(ORIGIN, undefined)).servers.megoocolab.headers.Authorization).toBe(
      `Bearer ${TOKEN_PLACEHOLDER}`,
    );
  });

  it("builds the OMP config", () => {
    expect(JSON.parse(ompConfig(ORIGIN, "mgc_x"))).toEqual({
      mcpServers: { megoocolab: { type: "http", url: URL, headers: { Authorization: "Bearer mgc_x" } } },
    });
    expect(JSON.parse(ompConfig(ORIGIN, undefined)).mcpServers.megoocolab.headers.Authorization).toBe(
      `Bearer ${TOKEN_PLACEHOLDER}`,
    );
  });
});
