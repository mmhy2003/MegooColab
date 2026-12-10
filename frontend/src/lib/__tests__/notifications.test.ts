import { describe, expect, it } from "vitest";

import { KIND_HINTS, KIND_LABELS } from "@/lib/notifications";

describe("notification kinds", () => {
  it("labels an answer to a question I asked", () => {
    expect(KIND_LABELS.question_answered).toBe("A question I asked was answered");
    expect(KIND_HINTS.question_answered).toBe("Asked from the web app or your IDE");
  });
});
