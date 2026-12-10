import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { DocList } from "@/components/kb/DocList";

const doc = (id: string, title: string, pinned: boolean) => ({
  id, folder_id: null, title, latest_revision: 1, updated_at: "2026-10-20T10:00:00Z", pinned,
});

afterEach(cleanup);

describe("DocList", () => {
  it("marks a pinned document", () => {
    render(<DocList documents={[doc("d1", "Start here", true), doc("d2", "Notes", false)]} folderId={null} />);
    const pinned = screen.getByRole("link", { name: /Start here/ });
    expect(within(pinned).getByLabelText("Pinned")).toBeInTheDocument();
    expect(within(screen.getByRole("link", { name: /Notes/ })).queryByLabelText("Pinned")).not.toBeInTheDocument();
  });
});
