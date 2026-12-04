import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SendButton } from "@/components/ui/SendButton";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("SendButton", () => {
  it("is named by its label alone and shows a decorative keycap hidden on phones", () => {
    render(<SendButton>Send</SendButton>);
    const button = screen.getByRole("button", { name: "Send" });
    const kbd = button.querySelector("kbd")!;
    expect(kbd).toHaveTextContent("Ctrl ↵");
    expect(kbd).toHaveAttribute("aria-hidden", "true");
    expect(kbd.className).toContain("max-md:hidden");
  });

  it("announces both send shortcuts", () => {
    render(<SendButton>Send</SendButton>);
    expect(screen.getByRole("button", { name: "Send" })).toHaveAttribute(
      "aria-keyshortcuts",
      "Control+Enter Meta+Enter",
    );
  });

  it("shows ⌘ on a Mac", () => {
    vi.spyOn(navigator, "userAgent", "get").mockReturnValue("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5)");
    render(<SendButton>Send</SendButton>);
    expect(screen.getByRole("button", { name: "Send" }).querySelector("kbd")).toHaveTextContent("⌘ ↵");
  });

  it("passes its props to the button", () => {
    render(
      <SendButton disabled variant="danger" className="ml-auto" type="submit">
        Request changes
      </SendButton>,
    );
    const button = screen.getByRole("button", { name: "Request changes" });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("type", "submit");
    expect(button.className).toContain("text-pink");
    expect(button.className).toContain("ml-auto");
  });

  it("calls onClick when enabled", async () => {
    const onClick = vi.fn();
    render(<SendButton onClick={onClick}>Send</SendButton>);
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(onClick).toHaveBeenCalledOnce();
  });
});
