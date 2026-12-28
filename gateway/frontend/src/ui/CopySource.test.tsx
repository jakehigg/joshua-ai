import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import CopySource, { COPIED_MS } from "./CopySource";

const SOURCE = ["---", "title: Party plan", "---", "", "Food for twenty people."].join("\n");

/** A clipboard that remembers what the button copied. */
function clipboard(): ReturnType<typeof vi.fn> {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  return writeText;
}

/** A browser with no clipboard API, as a page with no TLS has. */
function noClipboard(): void {
  Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
}

afterEach(() => {
  noClipboard();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("the copy button of a source", () => {
  it("copies the whole source, frontmatter included", () => {
    const writeText = clipboard();

    render(<CopySource text={SOURCE} />);
    fireEvent.click(screen.getByRole("button", { name: "Copy source" }));

    expect(writeText).toHaveBeenCalledWith(SOURCE);
  });

  it("says it copied for two seconds, then offers the copy again", () => {
    vi.useFakeTimers();
    clipboard();

    render(<CopySource text={SOURCE} />);
    fireEvent.click(screen.getByRole("button", { name: "Copy source" }));
    expect(screen.getByRole("button", { name: "Copied" })).toBeDefined();

    act(() => {
      vi.advanceTimersByTime(COPIED_MS);
    });
    expect(screen.getByRole("button", { name: "Copy source" })).toBeDefined();
  });

  it("shows the source in a selected text area when there is no clipboard", () => {
    noClipboard();
    const select = vi.spyOn(HTMLTextAreaElement.prototype, "select");

    render(<CopySource text={SOURCE} />);
    fireEvent.click(screen.getByRole("button", { name: "Copy source" }));

    const area = screen.getByLabelText("The source, to copy") as HTMLTextAreaElement;
    expect(area.value).toEqual(SOURCE);
    expect(area.readOnly).toBe(true);
    expect(select).toHaveBeenCalled();
    // Nothing was copied, so the button keeps its words.
    expect(screen.getByRole("button", { name: "Copy source" })).toBeDefined();
  });

  it("shows no text area while the clipboard works", () => {
    clipboard();

    render(<CopySource text={SOURCE} />);
    fireEvent.click(screen.getByRole("button", { name: "Copy source" }));

    expect(screen.queryByLabelText("The source, to copy")).toBeNull();
  });

  it("takes the class of the view it stands in", () => {
    clipboard();

    render(<CopySource text={SOURCE} className="d-copy" />);

    expect(screen.getByRole("button", { name: "Copy source" }).className).toContain("d-copy");
  });
});
