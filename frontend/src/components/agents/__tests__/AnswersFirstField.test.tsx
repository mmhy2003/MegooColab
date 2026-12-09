import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AnswersFirstField } from "@/components/agents/AnswersFirstField";

afterEach(cleanup);

describe("AnswersFirstField", () => {
  it("shows the stored value and the help line", () => {
    render(<AnswersFirstField value onSave={vi.fn(async () => true)} />);
    expect(screen.getByRole("checkbox", { name: "Answers questions first" })).toBeChecked();
    expect(screen.getByText("Questions")).toBeInTheDocument();
    expect(
      screen.getByText("Questions from other projects go to this agent first. If it's offline or busy, another agent answers."),
    ).toBeInTheDocument();
  });

  it("saves the new value when ticked and says Saved", async () => {
    const onSave = vi.fn(async () => true);
    render(<AnswersFirstField value={false} onSave={onSave} />);
    await userEvent.click(screen.getByRole("checkbox", { name: "Answers questions first" }));
    expect(onSave).toHaveBeenCalledWith(true);
    expect(await screen.findByText("Saved")).toBeInTheDocument();
  });

  it("saves false when unticked", async () => {
    const onSave = vi.fn(async () => true);
    render(<AnswersFirstField value onSave={onSave} />);
    await userEvent.click(screen.getByRole("checkbox", { name: "Answers questions first" }));
    expect(onSave).toHaveBeenCalledWith(false);
  });

  it("doesn't say Saved when the save failed", async () => {
    const onSave = vi.fn(async () => false);
    render(<AnswersFirstField value={false} onSave={onSave} />);
    await userEvent.click(screen.getByRole("checkbox", { name: "Answers questions first" }));
    expect(onSave).toHaveBeenCalled();
    expect(screen.queryByText("Saved")).not.toBeInTheDocument();
  });
});
