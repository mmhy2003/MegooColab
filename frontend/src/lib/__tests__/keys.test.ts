import { createElement, type FormEvent } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { isMac, isSendShortcut, SEND_KEYSHORTCUTS, sendShortcutLabel, submitOnSendShortcut } from "@/lib/keys";

describe("isSendShortcut", () => {
  it("is Ctrl+Enter or ⌘+Enter", () => {
    expect(isSendShortcut({ key: "Enter", ctrlKey: true, metaKey: false })).toBe(true);
    expect(isSendShortcut({ key: "Enter", ctrlKey: false, metaKey: true })).toBe(true);
  });

  it("is not plain Enter, Shift+Enter or Ctrl with another key", () => {
    expect(isSendShortcut({ key: "Enter", ctrlKey: false, metaKey: false })).toBe(false);
    const shiftEnter = { key: "Enter", ctrlKey: false, metaKey: false, shiftKey: true };
    expect(isSendShortcut(shiftEnter)).toBe(false);
    expect(isSendShortcut({ key: "a", ctrlKey: true, metaKey: false })).toBe(false);
  });
});

describe("isMac", () => {
  it("is true on macOS, iPhone and iPad", () => {
    expect(
      isMac("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15"),
    ).toBe(true);
    expect(isMac("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148")).toBe(true);
    expect(isMac("Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148")).toBe(true);
  });

  it("is false on Windows and Linux", () => {
    expect(
      isMac("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    ).toBe(false);
    expect(isMac("Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0")).toBe(false);
  });
});

describe("sendShortcutLabel", () => {
  it("reads ⌘ ↵ on a Mac and Ctrl ↵ elsewhere", () => {
    expect(sendShortcutLabel(true)).toBe("⌘ ↵");
    expect(sendShortcutLabel(false)).toBe("Ctrl ↵");
  });
});

describe("SEND_KEYSHORTCUTS", () => {
  it("lists both shortcuts", () => {
    expect(SEND_KEYSHORTCUTS).toBe("Control+Enter Meta+Enter");
  });
});

describe("submitOnSendShortcut", () => {
  function renderForm() {
    const onSubmit = vi.fn((e: FormEvent) => e.preventDefault());
    render(
      createElement("form", { onSubmit }, createElement("textarea", { "aria-label": "t", onKeyDown: submitOnSendShortcut })),
    );
    return { onSubmit, textarea: screen.getByLabelText("t") };
  }

  it("submits the form on Ctrl+Enter and prevents the default", () => {
    const { onSubmit, textarea } = renderForm();
    expect(fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true })).toBe(false);
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("does nothing on plain Enter", () => {
    const { onSubmit, textarea } = renderForm();
    expect(fireEvent.keyDown(textarea, { key: "Enter" })).toBe(true);
    expect(onSubmit).not.toHaveBeenCalled();
  });
});
