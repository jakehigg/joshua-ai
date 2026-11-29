import { describe, expect, it } from "vitest";
import type { HistoryMessage, HistoryPage } from "../api/client";
import {
  EMPTY_VIEW,
  appendMessage,
  fromServer,
  keepLocal,
  prependOlder,
  reconcile,
  updateMessage,
  type ChatMessage,
  type View,
} from "./store";

function row(id: number, extra: Partial<HistoryMessage> = {}): HistoryMessage {
  return { id, role: "person", text: `row ${id}`, status: "ok", at: "2026-01-01T10:00:00Z", ...extra };
}

function page(ids: number[], nextBefore: number | null = null): HistoryPage {
  return { messages: ids.map((id) => row(id)), nextBefore, pending: null };
}

function local(id: string, extra: Partial<ChatMessage> = {}): ChatMessage {
  return { id, role: "person", text: `local ${id}`, ts: "2026-01-01T10:00:00Z", state: "ok", ...extra };
}

const ids = (v: View) => v.messages.map((m) => m.serverId ?? m.id);

describe("history store", () => {
  it("maps a server row to a message", () => {
    expect(fromServer(row(7, { role: "joshua", status: "failed", turnId: "t-1", tools: ["calendar"] }))).toEqual({
      id: "s7",
      serverId: 7,
      role: "joshua",
      text: "row 7",
      ts: "2026-01-01T10:00:00Z",
      state: "failed",
      turnId: "t-1",
      tools: ["calendar"],
    });
  });

  it("keeps the spoken flag of a person row", () => {
    expect(fromServer(row(8, { spoken: true })).spoken).toBe(true);
    expect("spoken" in fromServer(row(9))).toBe(false);
  });

  it("keeps who wrote a row of a shared workspace", () => {
    expect(fromServer(row(10, { who: "Mia" })).who).toBe("Mia");
    expect("who" in fromServer(row(11))).toBe(false);
  });

  it("replaces the list with the server list", () => {
    const view: View = { messages: [fromServer(row(1)), local("old-done", { role: "joshua" })], nextBefore: null, pending: null };
    const next = reconcile(view, page([1, 2, 3]));
    expect(ids(next)).toEqual([1, 2, 3]);
    expect(next.nextBefore).toBeNull();
  });

  it("keeps an in-flight turn at the end until its done", () => {
    const person = local("p");
    const reply = local("r", { role: "joshua", state: "pending", text: "", forId: "p" });
    const view: View = { messages: [fromServer(row(1)), person, reply], nextBefore: null, pending: null };
    expect(ids(reconcile(view, page([1, 2])))).toEqual([1, 2, "p", "r"]);
    // After done the answer is no longer pending: the server rows replace both.
    const done = { ...view, messages: [fromServer(row(1)), person, { ...reply, state: "ok" as const }] };
    expect(ids(reconcile(done, page([1, 2, 3])))).toEqual([1, 2, 3]);
  });

  it("keeps a refused person message that was not retried", () => {
    const messages = [local("a", { refused: "Joshua is unreachable" }), local("b", { refused: "x", retried: true }), local("c")];
    expect(keepLocal(messages).map((m) => m.id)).toEqual(["a"]);
  });

  it("keeps the older pages when the new page joins them", () => {
    const view: View = { messages: [1, 2, 3, 4, 5].map((id) => fromServer(row(id))), nextBefore: 1, pending: null };
    const next = reconcile(view, page([4, 5, 6], 4));
    expect(ids(next)).toEqual([1, 2, 3, 4, 5, 6]);
    expect(next.nextBefore).toBe(1);
  });

  it("drops the older pages when the new page does not join them", () => {
    const view: View = { messages: [1, 2].map((id) => fromServer(row(id))), nextBefore: 1, pending: null };
    const next = reconcile(view, page([10, 11], 10));
    expect(ids(next)).toEqual([10, 11]);
    expect(next.nextBefore).toBe(10);
  });

  it("starts from an empty view and from an empty page", () => {
    expect(reconcile(EMPTY_VIEW, page([3, 4], 3))).toMatchObject({ nextBefore: 3 });
    expect(reconcile({ messages: [fromServer(row(1))], nextBefore: null, pending: null }, page([]))).toEqual(EMPTY_VIEW);
  });

  it("prepends the page before and keeps the order", () => {
    const view: View = { messages: [3, 4].map((id) => fromServer(row(id))), nextBefore: 3, pending: null };
    const next = prependOlder(view, page([1, 2], null));
    expect(ids(next)).toEqual([1, 2, 3, 4]);
    expect(next.nextBefore).toBeNull();
  });

  it("dedupes by id", () => {
    const view: View = { messages: [2, 3].map((id) => fromServer(row(id))), nextBefore: 2, pending: null };
    expect(ids(prependOlder(view, page([1, 2], null)))).toEqual([1, 2, 3]);
    expect(ids(reconcile(EMPTY_VIEW, page([1, 1, 2])))).toEqual([1, 2]);
  });

  it("appends and updates in memory", () => {
    const list = appendMessage([local("1")], local("2"));
    expect(updateMessage(list, "2", (m) => ({ text: `${m.text}!` })).map((m) => m.text)).toEqual([
      "local 1",
      "local 2!",
    ]);
    expect(localStorage.length).toBe(0);
  });
});

describe("a silent reply in a history page", () => {
  const page = (messages: HistoryMessage[], nextBefore: number | null = null): HistoryPage => ({ messages, nextBefore, pending: null });
  const row = (id: number, role: HistoryMessage["role"], text: string, status: HistoryMessage["status"] = "ok"): HistoryMessage => ({
    id,
    role,
    text,
    status,
    at: "2026-11-12T10:00:00Z",
  });

  it("is not listed, in the newest page or an older one", () => {
    const rows = [row(1, "person", "hi"), row(2, "joshua", " [IGNORE] \n"), row(3, "joshua", "hello")];
    expect(reconcile(EMPTY_VIEW, page(rows)).messages.map((m) => m.text)).toEqual(["hi", "hello"]);
    expect(prependOlder(EMPTY_VIEW, page(rows)).messages.map((m) => m.text)).toEqual(["hi", "hello"]);
  });

  it("keeps a person text of that word, and a failed row", () => {
    const rows = [row(1, "person", "[IGNORE]"), row(2, "joshua", "[IGNORE]", "failed")];
    expect(reconcile(EMPTY_VIEW, page(rows)).messages).toHaveLength(2);
  });
});

describe("pending and files in the view", () => {
  const PENDING = { turnId: "t-1", state: "running" as const, since: "2026-01-01T10:00:00Z", text: "hi" };

  it("takes the pending turn from the newest page, and clears it", () => {
    const withPending = reconcile(EMPTY_VIEW, { ...page([1]), pending: PENDING });
    expect(withPending.pending).toEqual(PENDING);
    expect(reconcile(withPending, page([1, 2])).pending).toBeNull();
    // An empty page says it too.
    expect(reconcile(withPending, page([])).pending).toBeNull();
  });

  it("keeps the pending turn when an older page is added", () => {
    const view: View = { messages: [fromServer(row(3))], nextBefore: 3, pending: PENDING };
    expect(prependOlder(view, page([1, 2]))).toMatchObject({ pending: PENDING });
  });

  it("keeps the files of a server row", () => {
    const files = [{ name: "a.jpg", mime: "image/jpeg", url: "/api/v1/files/wiki/a.jpg" }];
    expect(fromServer(row(4, { attachments: files })).attachments).toEqual(files);
    expect("attachments" in fromServer(row(5))).toBe(false);
  });
});

describe("the picture of a sent message", () => {
  const files = [{ name: "2026-plant.jpg", mime: "image/jpeg", url: "/api/v1/files/wiki/a.jpg" }];
  const photo = new File(["x"], "IMG_1.jpg", { type: "image/jpeg" });

  function sent(text: string): View {
    return { messages: [local("l1", { text, file: photo })], nextBefore: null, pending: null };
  }

  function served(text: string): HistoryPage {
    return { messages: [row(9, { text, attachments: files })], nextBefore: null, pending: null };
  }

  it("goes onto the row of the transcript, so the picture does not blink out", () => {
    const view = reconcile(sent("the rotation"), served("the rotation"));
    expect(view.messages.map((m) => m.serverId)).toEqual([9]);
    expect(view.messages[0]?.preview).toBe(photo);
  });

  it("matches the row of a file that was sent with no caption", () => {
    const view = reconcile(sent(""), served("(file attached — no caption)"));
    expect(view.messages[0]?.preview).toBe(photo);
  });

  it("stays on the row at the next refresh", () => {
    const once = reconcile(sent("the rotation"), served("the rotation"));
    const twice = reconcile(once, { ...served("the rotation"), nextBefore: 9 });
    expect(twice.messages[0]?.preview).toBe(photo);
  });

  it("goes onto no other message", () => {
    const view = reconcile(sent("the rotation"), served("another message"));
    expect(view.messages[0]?.preview).toBeUndefined();
    // A row with no file of its own never takes one either.
    expect(reconcile(sent("the rotation"), page([9])).messages[0]?.preview).toBeUndefined();
  });

  it("is not taken from a message that is still on screen on its own", () => {
    const waiting: View = {
      messages: [
        local("l1", { text: "the rotation", file: photo }),
        local("l2", { role: "joshua", text: "", state: "pending", forId: "l1" }),
      ],
      nextBefore: null,
      pending: null,
    };
    const view = reconcile(waiting, served("the rotation"));
    expect(view.messages.find((m) => m.serverId === 9)?.preview).toBeUndefined();
    expect(view.messages.find((m) => m.id === "l1")?.file).toBe(photo);
  });
});
