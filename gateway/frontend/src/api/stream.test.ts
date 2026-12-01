import { describe, expect, it } from "vitest";

import { EVENT_VERSION, clientId, parseLive, socketUrl } from "./stream";

function frame(extra: Record<string, unknown> = {}): string {
  return JSON.stringify({
    v: EVENT_VERSION,
    type: "message",
    chat: "alex",
    workspace: "w-1",
    turnId: "t-1",
    client: "c-7f3",
    row: { role: "person", text: "hi", status: "ok", at: "2026-11-20T10:00:00Z", who: "Mia" },
    ...extra,
  });
}

describe("the address of the chat socket", () => {
  it("is the stream route of the thread, on the scheme of the page", () => {
    expect(socketUrl("alex")).toBe("ws://localhost:3000/api/v1/chat/alex/stream");
    expect(socketUrl("alex", "w-1")).toBe(
      "ws://localhost:3000/api/v1/chat/alex/stream?workspace=w-1",
    );
    // A ref with a slash is one query value, not two path segments.
    expect(socketUrl("alex", "shared/plan")).toContain("?workspace=shared%2Fplan");
  });
});

describe("the id of this screen", () => {
  it("is one id for the life of the page", () => {
    expect(clientId()).toBe(clientId());
    // The turn route takes this shape and drops any other.
    expect(clientId()).toMatch(/^[A-Za-z0-9_-]{1,64}$/);
  });
});

describe("one event of the chat socket", () => {
  it("carries the thread, the turn, the screen and the row", () => {
    expect(parseLive(frame())).toEqual({
      type: "message",
      chat: "alex",
      workspace: "w-1",
      turnId: "t-1",
      client: "c-7f3",
      row: { role: "person", text: "hi", status: "ok", at: "2026-11-20T10:00:00Z", who: "Mia" },
    });
  });

  it("reads the answer of a turn and the tools it used", () => {
    const done = parseLive(
      frame({
        type: "done",
        row: {
          role: "joshua",
          text: "Hello",
          status: "ok",
          at: "2026-11-20T10:00:01Z",
          tools: ["recall", 7],
        },
      }),
    );
    expect(done?.type).toBe("done");
    expect(done?.row).toMatchObject({ role: "joshua", text: "Hello", tools: ["recall"] });
  });

  it("has no workspace in the main thread of a person", () => {
    expect(parseLive(frame({ workspace: null }))?.workspace).toBeNull();
  });

  it("carries no row on open and on ping", () => {
    expect(parseLive(frame({ type: "open", row: null }))).toMatchObject({ type: "open", row: null });
    expect(parseLive(frame({ type: "ping", row: null }))?.row).toBeNull();
  });

  it("carries the file of a message that is ready to serve", () => {
    const ready = parseLive(
      frame({
        type: "attachment",
        row: null,
        file: {
          messageId: 12,
          attachmentId: 0,
          name: "IMG_1.jpg",
          mime: "image/jpeg",
          size: 2048,
          url: "/api/v1/files/wiki/attachments/2026/11/a-b1c2.jpg",
        },
      }),
    );
    expect(ready).toMatchObject({
      type: "attachment",
      row: null,
      file: {
        messageId: 12,
        attachmentId: 0,
        name: "IMG_1.jpg",
        mime: "image/jpeg",
        size: 2048,
        url: "/api/v1/files/wiki/attachments/2026/11/a-b1c2.jpg",
      },
    });
  });

  it("is ignored when it names no file the viewer can serve", () => {
    // No file at all, no place in the message, and an address of another host.
    expect(parseLive(frame({ type: "attachment", row: null }))).toBeNull();
    expect(
      parseLive(frame({ type: "attachment", row: null, file: { messageId: 12, url: "/f.jpg" } })),
    ).toBeNull();
    expect(
      parseLive(
        frame({
          type: "attachment",
          row: null,
          file: { messageId: 12, attachmentId: 0, url: "https://example.test/f.jpg" },
        }),
      ),
    ).toBeNull();
  });

  it("carries the running charm of the thread on a status event", () => {
    const charm = { label: "Waiting on the developer run", since: "2026-01-01T10:00:00Z" };
    expect(parseLive(frame({ type: "status", row: null, running: charm }))).toMatchObject({
      type: "status",
      row: null,
      running: charm,
    });
    // The charm that has gone, and one with no line of its own, are both null,
    // and the key is on the event whatever its value.
    expect(parseLive(frame({ type: "status", row: null, running: null }))?.running).toBeNull();
    expect(
      parseLive(frame({ type: "status", row: null, running: { label: " " } }))?.running,
    ).toBeNull();
    expect(parseLive(frame({ type: "status", row: null }))).toHaveProperty("running", null);
  });

  it("is ignored when the screen does not know it", () => {
    // Not JSON, another version of the shape, and a type of a later release.
    expect(parseLive("ping")).toBeNull();
    expect(parseLive(frame({ v: EVENT_VERSION + 1 }))).toBeNull();
    expect(parseLive(frame({ type: "reaction" }))).toBeNull();
  });
});
