import { describe, expect, it } from "vitest";

import { mcpLevel } from "@/lib/tokens";

describe("mcpLevel", () => {
  it("is null without an MCP scope", () => {
    expect(mcpLevel({ scopes: [] })).toBeNull();
    expect(mcpLevel({ scopes: ["runner"] })).toBeNull();
  });

  it("is the token's one level", () => {
    expect(mcpLevel({ scopes: ["mcp_read"] })).toBe("mcp_read");
    expect(mcpLevel({ scopes: ["runner", "mcp_knowledge"] })).toBe("mcp_knowledge");
    expect(mcpLevel({ scopes: ["mcp", "runner"] })).toBe("mcp");
  });

  it("takes the highest when there are several", () => {
    expect(mcpLevel({ scopes: ["mcp_read", "mcp"] })).toBe("mcp");
    expect(mcpLevel({ scopes: ["mcp_knowledge", "mcp_read"] })).toBe("mcp_knowledge");
  });
});
