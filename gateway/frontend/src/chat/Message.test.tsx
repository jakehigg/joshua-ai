import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { ChatMessage } from "./store";
import { DocumentPanelProvider } from "./DocumentPanel";
import { Message, THUMB_BACKOFF_MS, THUMB_TRIES } from "./Message";
import { toneOf } from "./tone";

function show({
  showWho,
  mine,
  tone,
  ...extra
}: Partial<ChatMessage> & { showWho?: boolean; mine?: boolean; tone?: string }) {
  const message: ChatMessage = { id: "m1", role: "joshua", text: "", ts: "2026-01-01T10:00:00Z", state: "ok", ...extra };
  return render(
    <Message
      message={message}
      canRetry
      onRetry={() => undefined}
      showWho={showWho}
      mine={mine}
      tone={tone}
    />,
  ).container;
}

const ANSWER = "Payback is about **11 years**.\n\n```speech\nAbout eleven years at today's rates.\n```";
const WROTE = "I wrote it down.\n\n```artifact\ndocuments/sam/pumpkin-soup.md\n```";

describe("Message", () => {
  it("prints the answer without an old speech block, and shows no spoken line", () => {
    const c = show({ text: ANSWER });
    expect(c.querySelector("strong")?.textContent).toBe("11 years");
    expect(c.querySelector("pre")).toBeNull();
    expect(c.querySelector(".markdown")?.textContent).not.toContain("eleven");
    expect(c.querySelector(".spoken-line")).toBeNull();
  });

  it("takes the block out of a history row too, and keeps another code block", () => {
    expect(show({ text: ANSWER, serverId: 4 }).querySelector("pre")).toBeNull();
    const c = show({ text: "Plain.\n\n```py\nx = 1\n```" });
    expect(c.querySelector("pre code")).not.toBeNull();
  });

  it("hides a speech fence that is still arriving", () => {
    const c = show({ text: "Answer.\n\n```spe", state: "pending" });
    expect(c.querySelector("pre")).toBeNull();
    expect(c.querySelector(".markdown")?.textContent?.trim()).toBe("Answer.");
  });

  it("shows a document card instead of the artifact block", () => {
    const c = show({ text: WROTE });
    expect(c.querySelector("pre")).toBeNull();
    expect(c.querySelector(".markdown")?.textContent?.trim()).toBe("I wrote it down.");
    expect(c.querySelector(".artifact-slug")?.textContent).toBe("pumpkin-soup");
    expect(c.querySelector(".artifact-path")?.textContent).toBe("documents/sam/pumpkin-soup.md");
  });

  it("shows the card on a history row too, and both blocks of one answer", () => {
    expect(show({ text: WROTE, serverId: 7 }).querySelector(".artifact-card")).not.toBeNull();
    const c = show({ text: `${WROTE}\n\n\`\`\`speech\nI wrote it down.\n\`\`\`` });
    expect(c.querySelector(".artifact-card")).not.toBeNull();
    expect(c.querySelector("pre")).toBeNull();
  });

  it("hides an artifact fence that is still arriving", () => {
    const c = show({ text: "I wrote it down.\n\n```artif", state: "pending" });
    expect(c.querySelector("pre")).toBeNull();
    expect(c.querySelector(".artifact-card")).toBeNull();
    expect(c.querySelector(".artifact-missing")).toBeNull();
    expect(c.querySelector(".markdown")?.textContent?.trim()).toBe("I wrote it down.");
  });

  it("shows one plain line for a path that is not a document path", () => {
    const c = show({ text: "Done.\n\n```artifact\nthe soup recipe\n```" });
    expect(c.querySelector(".artifact-card")).toBeNull();
    expect(c.querySelector(".artifact-missing")?.textContent).toBe(
      "Joshua pointed at a document that is not there",
    );
  });

  it("prints a person message in a bubble, with no voice glyph", () => {
    show({ role: "person", text: "How long?", spoken: true });
    expect(screen.getByText("How long?", { exact: false }).className).toBe("bubble");
    expect(screen.queryByLabelText("sent by voice")).toBeNull();
  });

  it("shows a chip with the file name on a message that carried one", () => {
    const c = show({ role: "person", text: "what is on this?", fileName: "photo.png" });
    expect(c.querySelector(".file-chip")?.textContent).toBe("📎photo.png");
    expect(c.querySelector(".bubble")?.textContent).toContain("what is on this?");
    expect(show({ role: "person", text: "no file" }).querySelector(".file-chip")).toBeNull();
  });

  it("names who wrote a person message when the list asks for the name", () => {
    const named = show({ role: "person", text: "I'll bring pie", who: "Mia", showWho: true });
    expect(named.querySelector(".msg-who")?.textContent).toBe("Mia");
    // The rest of a run from the same person has no line of its own.
    expect(show({ role: "person", text: "and cider", who: "Mia" }).querySelector(".msg-who")).toBeNull();
    // A thread of one person carries no name at all.
    expect(show({ role: "person", text: "hi", showWho: true }).querySelector(".msg-who")).toBeNull();
  });

  it("stands the message of another person at the left, in the colour it is given", () => {
    const tone = toneOf("Mia");
    const other = show({ role: "person", text: "I'll bring pie", who: "Mia", showWho: true, mine: false, tone });
    expect(other.querySelector("article")?.className).toBe("msg msg-person msg-other");
    expect(other.querySelector(".bubble")?.className).toBe(`bubble ${tone}`);
  });

  it("keeps the person's own message at the right, in its colour too", () => {
    const tone = toneOf("Alex");
    const own = show({ role: "person", text: "the oven is mine", who: "Alex", tone });
    expect(own.querySelector("article")?.className).toBe("msg msg-person");
    expect(own.querySelector(".bubble")?.className).toBe(`bubble ${tone}`);
  });

  it("marks an answer as Joshua's when the list asks for the name", () => {
    const named = show({ text: "Noted.", showWho: true });
    expect(named.querySelector(".msg-who")?.textContent).toBe("Joshua");
    expect(show({ text: "Noted." }).querySelector(".msg-who")).toBeNull();
  });

  it("prints a person message's text as plain text", () => {
    const c = show({ role: "person", text: "```speech\nx\n```" });
    expect(c.querySelector(".bubble")?.textContent).toBe("```speech\nx\n```");
  });
});

describe("a message with a file", () => {
  const base = { id: "m", role: "person" as const, text: "look", ts: "2026-01-01T10:00:00Z", state: "ok" as const };

  it("shows a photo of the history as a thumbnail that opens the image", () => {
    render(
      <Message
        message={{ ...base, attachments: [{ name: "IMG_1.jpg", mime: "image/jpeg", url: "/api/v1/files/wiki/a.jpg" }] }}
        canRetry
        onRetry={() => undefined}
      />,
    );
    const img = screen.getByAltText("IMG_1.jpg");
    expect(img.getAttribute("src")).toBe("/api/v1/files/wiki/a.jpg");
    expect(img.closest("a")?.getAttribute("href")).toBe("/api/v1/files/wiki/a.jpg");
  });

  it("shows a file with no address as a chip that is not a link", () => {
    render(
      <Message
        message={{ ...base, attachments: [{ name: "x.jpg", mime: "image/jpeg" }] }}
        canRetry
        onRetry={() => undefined}
      />,
    );
    expect(screen.getByText("x.jpg").closest("a")).toBeNull();
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("shows the photo that was just sent from memory, and revokes it on unmount", () => {
    const create = vi.fn(() => "blob:photo");
    const revoke = vi.fn();
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: create, revokeObjectURL: revoke }));
    const file = new File(["pixels"], "photo.png", { type: "image/png" });
    const { unmount } = render(
      <Message message={{ ...base, fileName: "photo.png", file }} canRetry onRetry={() => undefined} />,
    );
    expect(screen.getByAltText("photo.png").getAttribute("src")).toBe("blob:photo");
    unmount();
    expect(revoke).toHaveBeenCalledWith("blob:photo");
    vi.unstubAllGlobals();
  });

  it("says that a queued turn waits", () => {
    render(
      <Message
        message={{ ...base, role: "joshua", text: "", state: "pending", waiting: true, ts: new Date().toISOString() }}
        canRetry
        onRetry={() => undefined}
      />,
    );
    expect(screen.getByText("Waiting for Joshua to finish another turn…")).toBeTruthy();
  });
});

describe("a photo in a message", () => {
  const base = { id: "m", role: "person" as const, text: "(file attached — no caption)", ts: "2026-01-01T10:00:00Z", state: "ok" as const };
  const photo = { name: "IMG_1.jpg", mime: "image/jpeg", url: "/api/v1/files/wiki/attachments/a.jpg" };

  it("sits above the bubble with no frame, and a file with no caption has no bubble", () => {
    const { container } = render(
      <Message message={{ ...base, attachments: [photo] }} canRetry onRetry={() => undefined} />,
    );
    expect(container.querySelector(".msg-media .thumb")).not.toBeNull();
    expect(container.querySelector(".bubble")).toBeNull();
  });

  it("keeps the bubble for a real caption", () => {
    const { container } = render(
      <Message message={{ ...base, text: "the rotation", attachments: [photo] }} canRetry onRetry={() => undefined} />,
    );
    expect(container.querySelector(".bubble")?.textContent).toBe("the rotation");
    expect(container.querySelector(".msg-media + .bubble")).not.toBeNull();
  });

  it("opens in the panel of the chat on a tap, and not as a page", () => {
    const open = vi.fn();
    const panel = { shown: null, title: null, error: null, reloads: 0, view: null, live: true, show: vi.fn(), open, close: vi.fn(), reload: vi.fn(), retry: vi.fn() };
    render(
      <DocumentPanelProvider panel={panel}>
        <Message message={{ ...base, attachments: [photo] }} canRetry onRetry={() => undefined} />
      </DocumentPanelProvider>,
    );
    const link = screen.getByAltText("IMG_1.jpg").closest("a") as HTMLAnchorElement;
    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    link.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
    expect(open).toHaveBeenCalledWith({ type: "image", image: { url: photo.url, title: "IMG_1.jpg" } });
  });

  it("is a plain link outside a chat screen", () => {
    render(<Message message={{ ...base, attachments: [photo] }} canRetry onRetry={() => undefined} />);
    const event = new MouseEvent("click", { bubbles: true, cancelable: true });
    (screen.getByAltText("IMG_1.jpg").closest("a") as HTMLAnchorElement).dispatchEvent(event);
    expect(event.defaultPrevented).toBe(false);
  });
});

describe("a photo that is still being stored", () => {
  const base = { id: "m", role: "person" as const, text: "", ts: "2026-01-01T10:00:00Z", state: "ok" as const };
  const photo = { name: "IMG_1.jpg", mime: "image/jpeg", url: "/api/v1/files/wiki/attachments/a.jpg" };

  function shown(container: HTMLElement) {
    return container.querySelector(".thumb-box") as HTMLElement;
  }

  it("stands in its own shape until the image answers", () => {
    const { container } = render(
      <Message message={{ ...base, attachments: [photo] }} canRetry onRetry={() => undefined} />,
    );
    expect(shown(container).classList.contains("waiting")).toBe(true);
    fireEvent.load(screen.getByAltText("IMG_1.jpg"));
    expect(shown(container).classList.contains("waiting")).toBe(false);
  });

  it("asks again a few times, then says it did not load, and never shows a dead glyph", () => {
    vi.useFakeTimers();
    try {
      const { container } = render(
        <Message message={{ ...base, attachments: [photo] }} canRetry onRetry={() => undefined} />,
      );
      for (let n = 1; n <= THUMB_TRIES; n += 1) {
        fireEvent.error(screen.getByAltText("IMG_1.jpg"));
        // The image is still there, in its box, while it waits for the try.
        expect(shown(container).classList.contains("waiting")).toBe(true);
        act(() => void vi.advanceTimersByTime(THUMB_BACKOFF_MS * n));
        expect(screen.getByAltText("IMG_1.jpg").getAttribute("src")).toBe(`${photo.url}?try=${n}`);
      }
      // After the last try the photo is a chip that says so, not a broken image.
      fireEvent.error(screen.getByAltText("IMG_1.jpg"));
      expect(container.querySelector("img")).toBeNull();
      expect(container.querySelector(".thumb-failed")?.textContent).toContain("did not load");
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows the local preview of a file this screen just sent", () => {
    const create = vi.fn(() => "blob:local");
    vi.stubGlobal("URL", { createObjectURL: create, revokeObjectURL: vi.fn() });
    try {
      const file = new File(["x"], "IMG_2.jpg", { type: "image/jpeg" });
      render(<Message message={{ ...base, file }} canRetry onRetry={() => undefined} />);
      expect(screen.getByAltText("IMG_2.jpg").getAttribute("src")).toBe("blob:local");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("keeps the sent bytes in the box until the stored photo answers", () => {
    vi.stubGlobal("URL", { createObjectURL: () => "blob:local", revokeObjectURL: vi.fn() });
    try {
      const file = new File(["x"], "IMG_1.jpg", { type: "image/jpeg" });
      const { container } = render(
        <Message
          message={{ ...base, serverId: 7, attachments: [photo], preview: file }}
          canRetry
          onRetry={() => undefined}
        />,
      );
      const box = shown(container);
      // The local photo stands in the box, so no empty placeholder shows.
      expect(box.classList.contains("holding")).toBe(true);
      expect(box.classList.contains("waiting")).toBe(false);
      const sources = [...container.querySelectorAll("img")].map((img) => img.getAttribute("src"));
      expect(sources).toEqual(["blob:local", photo.url]);
      // The stored photo answers: the box swaps to it, and nothing else is left.
      fireEvent.load(container.querySelector("img.served") as HTMLImageElement);
      expect(shown(container).classList.contains("holding")).toBe(false);
      expect([...container.querySelectorAll("img")].map((img) => img.getAttribute("src"))).toEqual([
        photo.url,
      ]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("leaves the sent bytes on screen when the stored photo never answers", () => {
    vi.useFakeTimers();
    vi.stubGlobal("URL", { createObjectURL: () => "blob:local", revokeObjectURL: vi.fn() });
    try {
      const file = new File(["x"], "IMG_1.jpg", { type: "image/jpeg" });
      const { container } = render(
        <Message
          message={{ ...base, serverId: 7, attachments: [photo], preview: file }}
          canRetry
          onRetry={() => undefined}
        />,
      );
      for (let n = 1; n <= THUMB_TRIES + 1; n += 1) {
        fireEvent.error(container.querySelector("img.served") as HTMLImageElement);
        act(() => void vi.advanceTimersByTime(THUMB_BACKOFF_MS * n));
      }
      expect(container.querySelector(".thumb-failed")).toBeNull();
      expect(screen.getByAltText("IMG_1.jpg").getAttribute("src")).toBe("blob:local");
    } finally {
      vi.unstubAllGlobals();
      vi.useRealTimers();
    }
  });
});

describe("a photo the pipeline has not finished with", () => {
  const base = { id: "m", role: "person" as const, text: "", ts: "2026-01-01T10:00:00Z", state: "ok" as const };
  const waiting = { name: "IMG_1.jpg", mime: "image/jpeg", ready: false };

  it("keeps the place of the picture and asks for no file", () => {
    const { container } = render(
      <Message message={{ ...base, serverId: 7, attachments: [waiting] }} canRetry onRetry={() => undefined} />,
    );
    const box = container.querySelector(".thumb-box") as HTMLElement;
    expect(box.classList.contains("waiting")).toBe(true);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("a")).toBeNull();
    expect(box.getAttribute("aria-label")).toBe("IMG_1.jpg is still arriving");
  });

  it("shows the sent bytes instead, when this screen holds them", () => {
    vi.stubGlobal("URL", { createObjectURL: () => "blob:local", revokeObjectURL: vi.fn() });
    try {
      const file = new File(["x"], "IMG_1.jpg", { type: "image/jpeg" });
      const { container } = render(
        <Message
          message={{ ...base, serverId: 7, attachments: [waiting], preview: file }}
          canRetry
          onRetry={() => undefined}
        />,
      );
      expect(screen.getByAltText("IMG_1.jpg").getAttribute("src")).toBe("blob:local");
      expect(container.querySelector(".thumb-box")).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("shows the picture once the socket says the file is ready", () => {
    const ready = { ...waiting, ready: true, url: "/api/v1/files/wiki/attachments/2026/11/a-b1c2.jpg" };
    render(
      <Message message={{ ...base, serverId: 7, attachments: [ready] }} canRetry onRetry={() => undefined} />,
    );
    expect(screen.getByAltText("IMG_1.jpg").getAttribute("src")).toBe(ready.url);
  });

  it("is a chip for a file that is not a photo", () => {
    const { container } = render(
      <Message
        message={{
          ...base,
          serverId: 7,
          attachments: [{ name: "bill.pdf", mime: "application/pdf", size: 2048, ready: false }],
        }}
        canRetry
        onRetry={() => undefined}
      />,
    );
    const chip = container.querySelector(".file-chip") as HTMLElement;
    expect(chip.textContent).toContain("bill.pdf");
    expect(chip.textContent).toContain("2 KB");
    expect(chip.closest("a")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
  });
});

describe("a file that is not a photo", () => {
  const base = { id: "m", role: "person" as const, text: "read this", ts: "2026-01-01T10:00:00Z", state: "ok" as const };

  it("is a chip with its name and its size, and no image", () => {
    const pdf = { name: "bill.pdf", mime: "application/pdf", size: 2048, url: "/api/v1/files/attachments/2026/11/bill.pdf" };
    const { container } = render(
      <Message message={{ ...base, attachments: [pdf] }} canRetry onRetry={() => undefined} />,
    );
    const chip = container.querySelector(".file-chip") as HTMLElement;
    expect(chip.textContent).toContain("bill.pdf");
    expect(chip.textContent).toContain("2 KB");
    expect(container.querySelector("img")).toBeNull();
  });

  it("is a chip for the file this screen just sent too", () => {
    vi.stubGlobal("URL", { createObjectURL: () => "blob:local", revokeObjectURL: vi.fn() });
    try {
      const file = new File([new Uint8Array(3 * 1024 * 1024)], "bill.pdf", {
        type: "application/pdf",
      });
      const { container } = render(
        <Message message={{ ...base, file }} canRetry onRetry={() => undefined} />,
      );
      expect(container.querySelector(".file-chip")?.textContent).toContain("bill.pdf");
      expect(container.querySelector(".file-chip")?.textContent).toContain("3.0 MB");
      expect(container.querySelector("img")).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
