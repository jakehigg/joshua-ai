import { describe, expect, it } from "vitest";
import type { HistoryMessage, HistoryPage, Running } from "../api/client";
import type { LiveEvent, LiveRow } from "../api/stream";
import {
  EMPTY_VIEW,
  appendMessage,
  applyLive,
  applyReady,
  applyStatus,
  fromServer,
  keepLocal,
  prependOlder,
  reachedTurn,
  reconcile,
  updateMessage,
  type ChatMessage,
  type View,
} from "./store";

function row(id: number, extra: Partial<HistoryMessage> = {}): HistoryMessage {
  return { id, role: "person", text: `row ${id}`, status: "ok", at: "2026-01-01T10:00:00Z", ...extra };
}

function page(ids: number[], nextBefore: number | null = null): HistoryPage {
  return { messages: ids.map((id) => row(id)), nextBefore, pending: null, running: null };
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
    const view: View = { messages: [fromServer(row(1)), local("old-done", { role: "joshua" })], nextBefore: null, pending: null, running: null };
    const next = reconcile(view, page([1, 2, 3]));
    expect(ids(next)).toEqual([1, 2, 3]);
    expect(next.nextBefore).toBeNull();
  });

  it("keeps an in-flight turn at the end until its done", () => {
    const person = local("p");
    const reply = local("r", { role: "joshua", state: "pending", text: "", forId: "p" });
    const view: View = { messages: [fromServer(row(1)), person, reply], nextBefore: null, pending: null, running: null };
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
    const view: View = { messages: [1, 2, 3, 4, 5].map((id) => fromServer(row(id))), nextBefore: 1, pending: null, running: null };
    const next = reconcile(view, page([4, 5, 6], 4));
    expect(ids(next)).toEqual([1, 2, 3, 4, 5, 6]);
    expect(next.nextBefore).toBe(1);
  });

  it("drops the older pages when the new page does not join them", () => {
    const view: View = { messages: [1, 2].map((id) => fromServer(row(id))), nextBefore: 1, pending: null, running: null };
    const next = reconcile(view, page([10, 11], 10));
    expect(ids(next)).toEqual([10, 11]);
    expect(next.nextBefore).toBe(10);
  });

  it("starts from an empty view and from an empty page", () => {
    expect(reconcile(EMPTY_VIEW, page([3, 4], 3))).toMatchObject({ nextBefore: 3 });
    expect(reconcile({ messages: [fromServer(row(1))], nextBefore: null, pending: null, running: null }, page([]))).toEqual(EMPTY_VIEW);
  });

  it("prepends the page before and keeps the order", () => {
    const view: View = { messages: [3, 4].map((id) => fromServer(row(id))), nextBefore: 3, pending: null, running: null };
    const next = prependOlder(view, page([1, 2], null));
    expect(ids(next)).toEqual([1, 2, 3, 4]);
    expect(next.nextBefore).toBeNull();
  });

  it("dedupes by id", () => {
    const view: View = { messages: [2, 3].map((id) => fromServer(row(id))), nextBefore: 2, pending: null, running: null };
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
  const page = (messages: HistoryMessage[], nextBefore: number | null = null): HistoryPage => ({ messages, nextBefore, pending: null, running: null });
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

describe("a row of the chat socket", () => {
  const liveRow = (extra: Partial<LiveRow> = {}): LiveRow => ({
    role: "joshua",
    text: "",
    status: "ok",
    at: "2026-11-20T10:00:00Z",
    ...extra,
  });
  const live = (type: LiveEvent["type"], row: LiveRow, turnId = "t-1"): LiveEvent => ({
    type,
    chat: "alex",
    workspace: "w-1",
    turnId,
    client: "c-other",
    row,
  });

  it("adds the message of another person, with their name", () => {
    const next = applyLive([], live("message", liveRow({ role: "person", text: "hi", who: "Mia" })));
    expect(next).toHaveLength(1);
    expect(next[0]).toMatchObject({
      role: "person",
      text: "hi",
      who: "Mia",
      state: "ok",
      live: true,
      turnId: "t-1",
    });
    expect(next[0]?.serverId).toBeUndefined();
  });

  it("grows the answer chunk by chunk and ends it on done", () => {
    let messages = applyLive([], live("delta", liveRow({ text: "Hel" })));
    expect(messages[0]).toMatchObject({ role: "joshua", text: "Hel", state: "pending" });
    messages = applyLive(messages, live("delta", liveRow({ text: "lo" })));
    expect(messages[0]?.text).toBe("Hello");
    messages = applyLive(messages, live("done", liveRow({ text: "Hello", tools: ["recall"] })));
    expect(messages).toHaveLength(1);
    expect(messages[0]).toMatchObject({ text: "Hello", state: "ok", tools: ["recall"] });
  });

  it("shows a turn that failed", () => {
    const messages = applyLive(
      applyLive([], live("delta", liveRow({ text: "Hel" }))),
      live("error", liveRow({ status: "failed", error: "Joshua could not finish" })),
    );
    expect(messages[0]).toMatchObject({ state: "failed", error: "Joshua could not finish" });
  });

  it("adds nothing to a row the screen already shows", () => {
    // The person's own turn, as useTurn.ts put it on screen, and a row a
    // history page brought: neither is a live row.
    const own = local("p", { turnId: "t-1" });
    expect(applyLive([own], live("message", liveRow({ role: "person", text: "hi" })))).toEqual([own]);
    const answer = fromServer(row(4, { role: "joshua", text: "Hello", turnId: "t-1" }));
    expect(applyLive([answer], live("done", liveRow({ text: "Hello" })))).toEqual([answer]);
  });

  it("is ignored with no row and with no turn", () => {
    const empty = { ...live("message", liveRow()), row: null };
    expect(applyLive([], empty)).toEqual([]);
    expect(applyLive([], live("message", liveRow(), ""))).toEqual([]);
  });

  it("stays on screen until a page brings the same row", () => {
    const pushed = applyLive([], live("message", liveRow({ role: "person", text: "hi" })));
    const view: View = { messages: pushed, nextBefore: null, pending: null, running: null };
    // The page does not hold the row of that turn yet: the live row stays.
    expect(reconcile(view, page([1])).messages.map((m) => m.text)).toEqual(["row 1", "hi"]);
    // The page brings it, with its transcript id: the live row goes.
    const fresh = { ...page([1, 2]), messages: [row(1), row(2, { turnId: "t-1" })] };
    const next = reconcile(view, fresh);
    expect(next.messages.map((m) => m.serverId)).toEqual([1, 2]);
  });
});

describe("a file of the chat socket that is ready to serve", () => {
  const file = {
    messageId: 4,
    attachmentId: 0,
    name: "IMG_1.jpg",
    mime: "image/jpeg",
    size: 2048,
    url: "/api/v1/files/wiki/attachments/2026/11/a-b1c2.jpg",
  };
  const ready = (extra: Partial<LiveEvent["file"] & object> = {}): LiveEvent => ({
    type: "attachment",
    chat: "alex",
    workspace: null,
    turnId: "",
    client: "",
    row: null,
    file: { ...file, ...extra },
  });
  const waiting = (): ChatMessage =>
    fromServer(
      row(4, { text: "look", attachments: [{ name: "IMG_1.jpg", mime: "image/jpeg", ready: false }] }),
    );

  it("puts the address on the file of that message", () => {
    const next = applyReady([waiting()], ready());
    expect(next[0]?.attachments).toEqual([
      { name: "IMG_1.jpg", mime: "image/jpeg", size: 2048, url: file.url, ready: true },
    ]);
  });

  it("changes only the file it names", () => {
    const two = fromServer(
      row(4, {
        attachments: [
          { name: "IMG_1.jpg", mime: "image/jpeg", ready: false },
          { name: "IMG_2.jpg", mime: "image/jpeg", ready: false },
        ],
      }),
    );
    const next = applyReady([two], ready({ attachmentId: 1, name: "IMG_2.jpg" }));
    expect(next[0]?.attachments?.map((f) => f.ready)).toEqual([false, true]);
  });

  it("changes nothing the screen does not hold", () => {
    // Another message, a place the message has no file for, and a message
    // with no file at all: the next history page brings the row with its files.
    const shown = [waiting()];
    expect(applyReady(shown, ready({ messageId: 9 }))).toEqual(shown);
    expect(applyReady(shown, ready({ attachmentId: 3 }))).toEqual(shown);
    expect(applyReady([fromServer(row(4))], ready())).toEqual([fromServer(row(4))]);
    expect(applyReady(shown, { ...ready(), file: undefined })).toEqual(shown);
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
    const view: View = { messages: [fromServer(row(3))], nextBefore: 3, pending: PENDING, running: null };
    expect(prependOlder(view, page([1, 2]))).toMatchObject({ pending: PENDING });
  });

  it("keeps the files of a server row", () => {
    const files = [{ name: "a.jpg", mime: "image/jpeg", url: "/api/v1/files/wiki/a.jpg" }];
    expect(fromServer(row(4, { attachments: files })).attachments).toEqual(files);
    expect("attachments" in fromServer(row(5))).toBe(false);
  });
});

describe("the running charm of the thread", () => {
  const charm = { label: "Waiting on the developer run", since: "2026-01-01T10:00:00Z" };
  const event = (type: LiveEvent["type"], extra: Partial<LiveEvent> = {}): LiveEvent => ({
    type,
    chat: "alex",
    workspace: "w-1",
    turnId: "t-1",
    client: "c-other",
    row: null,
    ...extra,
  });
  const status = (running: Running | null): LiveEvent => event("status", { running });

  it("goes on screen while the job runs and off when it ends", () => {
    const working = applyStatus(EMPTY_VIEW, status(charm));
    expect(working.running).toEqual(charm);
    // The end of the last job carries null, which takes the line away.
    expect(applyStatus(working, status(null)).running).toBeNull();
  });

  it("changes nothing on another event, and survives an older page", () => {
    const working = applyStatus(EMPTY_VIEW, status(charm));
    expect(applyStatus(working, event("done"))).toBe(working);
    // A `status` with no charm of its own, from a client of a later release.
    expect(applyStatus(working, event("status"))).toBe(working);
    expect(prependOlder(working, page([1])).running).toEqual(charm);
  });

  it("is what the newest page says", () => {
    const working = applyStatus(EMPTY_VIEW, status(charm));
    expect(reconcile(working, page([1])).running).toBeNull();
    expect(reconcile(working, { ...page([1]), running: charm }).running).toEqual(charm);
  });
});

describe("the picture of a sent message", () => {
  const files = [{ name: "2026-plant.jpg", mime: "image/jpeg", url: "/api/v1/files/wiki/a.jpg" }];
  const photo = new File(["x"], "IMG_1.jpg", { type: "image/jpeg" });

  function sent(text: string): View {
    return { messages: [local("l1", { text, file: photo })], nextBefore: null, pending: null, running: null };
  }

  function served(text: string): HistoryPage {
    return { messages: [row(9, { text, attachments: files })], nextBefore: null, pending: null, running: null };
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
      running: null,
    };
    const view = reconcile(waiting, served("the rotation"));
    expect(view.messages.find((m) => m.serverId === 9)?.preview).toBeUndefined();
    expect(view.messages.find((m) => m.id === "l1")?.file).toBe(photo);
  });
});

describe("the words of a draft that reached a turn", () => {
  const thread = (texts: string[]): View => ({
    messages: texts.map((text, i) => fromServer(row(i + 1, { text }))),
    nextBefore: null,
    pending: null,
    running: null,
  });

  it("are the newest message of the person", () => {
    expect(reachedTurn("merge it", thread(["look at it", "merge it"]), [])).toBe(true);
    // The words stand further up the thread: a send of them now was lost.
    expect(reachedTurn("merge it", thread(["merge it", "look at it"]), [])).toBe(false);
    expect(reachedTurn("merge it", thread(["look at it"]), [])).toBe(false);
    expect(reachedTurn("", thread([]), [])).toBe(false);
  });

  it("are a message the hold holds for the next turn", () => {
    const held = [{ id: "h1", text: "merge it", at: "2026-01-01T10:00:00Z" }];
    expect(reachedTurn("merge it", thread(["look at it"]), held)).toBe(true);
    expect(reachedTurn("ship it", thread(["look at it"]), held)).toBe(false);
  });

  it("are the message of the turn in flight", () => {
    const view: View = {
      ...thread([]),
      pending: { turnId: "t-1", state: "running", since: "2026-01-01T10:00:00Z", text: "merge it" },
    };
    expect(reachedTurn("merge it", view, [])).toBe(true);
    expect(reachedTurn("ship it", view, [])).toBe(false);
  });
});
