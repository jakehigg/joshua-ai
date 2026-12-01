import { afterEach, describe, expect, it, vi } from "vitest";
import { repliesWith, stubXhr } from "../chat/fakeXhr";
import {
  addHeld,
  ApiError,
  ConnectionLost,
  dropHeld,
  getDocumentMeta,
  getHistory,
  listHeld,
  postTurn,
  readDraft,
  saveDraft,
  takeHeld,
  type TurnFrame,
} from "./client";

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

describe("getHistory", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("maps the answer and sends limit and before", async () => {
    const fetch = vi.fn(async () =>
      json({
        messages: [
          { id: 3, role: "person", text: "hi", status: "ok", at: "2026-01-01T10:00:00Z", turnId: "t-1" },
          { id: 4, role: "joshua", text: "[error] boom", status: "failed", at: "2026-01-01T10:00:02Z", tools: ["a", 1] },
          { id: 5, role: "other", text: 9, at: null },
          { id: 7, role: "person", text: "by voice", status: "ok", at: "", spoken: true },
          { id: 8, role: "joshua", text: "not a person", status: "ok", at: "", spoken: true },
          { id: 9, role: "person", text: "bad flag", status: "ok", at: "", spoken: "yes" },
          { id: 10, role: "person", text: "I'll bring pie", status: "ok", at: "", who: "Mia" },
          { id: 11, role: "joshua", text: "not a person", status: "ok", at: "", who: "Mia" },
          { id: 12, role: "person", text: "no name", status: "ok", at: "", who: "" },
          { id: "6", role: "person", text: "dropped" },
          null,
        ],
        nextBefore: 3,
      }),
    );
    vi.stubGlobal("fetch", fetch);
    const page = await getHistory("alex", { limit: 50, before: 7 });
    expect(fetch).toHaveBeenCalledWith("/api/v1/chat/alex/history?limit=50&before=7", expect.anything());
    expect(page).toEqual({
      messages: [
        { id: 3, role: "person", text: "hi", status: "ok", at: "2026-01-01T10:00:00Z", turnId: "t-1" },
        { id: 4, role: "joshua", text: "[error] boom", status: "failed", at: "2026-01-01T10:00:02Z", tools: ["a"] },
        { id: 5, role: "system", text: "", status: "ok", at: "" },
        { id: 7, role: "person", text: "by voice", status: "ok", at: "", spoken: true },
        { id: 8, role: "joshua", text: "not a person", status: "ok", at: "" },
        { id: 9, role: "person", text: "bad flag", status: "ok", at: "" },
        { id: 10, role: "person", text: "I'll bring pie", status: "ok", at: "", who: "Mia" },
        { id: 11, role: "joshua", text: "not a person", status: "ok", at: "" },
        { id: 12, role: "person", text: "no name", status: "ok", at: "" },
      ],
      nextBefore: 3,
      pending: null,
      running: null,
    });
  });

  it("asks with no query when no option is given, and reads a bad cursor as null", async () => {
    const fetch = vi.fn(async () => json({ messages: "nope", nextBefore: "3" }));
    vi.stubGlobal("fetch", fetch);
    expect(await getHistory("mia")).toEqual({
      messages: [],
      nextBefore: null,
      pending: null,
      running: null,
    });
    expect(fetch).toHaveBeenCalledWith("/api/v1/chat/mia/history", expect.anything());
  });

  it("sends the workspace as a query value, and none without one", async () => {
    const fetch = vi.fn(async () => json({ messages: [], nextBefore: null }));
    vi.stubGlobal("fetch", fetch);
    await getHistory("alex", { limit: 5, workspace: "notes" });
    expect(fetch).toHaveBeenCalledWith("/api/v1/chat/alex/history?limit=5&workspace=notes", expect.anything());
    await getHistory("alex", { limit: 5 });
    expect(fetch).toHaveBeenLastCalledWith("/api/v1/chat/alex/history?limit=5", expect.anything());
  });

  it("throws ApiError with the route's message and reason for a non-2xx answer", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => json({ error: "Joshua is unreachable", reason: "core_unavailable" }, 503)),
    );
    const err = await getHistory("alex").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(503);
    expect((err as ApiError).message).toBe("Joshua is unreachable");
    expect((err as ApiError).reason).toBe("core_unavailable");
  });

  it("throws ConnectionLost when fetch fails, and passes an abort through", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))));
    await expect(getHistory("alex")).rejects.toBeInstanceOf(ConnectionLost);
    const abort = Object.assign(new Error("aborted"), { name: "AbortError" });
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(abort)));
    await expect(getHistory("alex")).rejects.toBe(abort);
  });

  it("throws ConnectionLost for a body that is not JSON", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("not json", { status: 200 })));
    await expect(getHistory("alex")).rejects.toBeInstanceOf(ConnectionLost);
  });
});

describe("getDocumentMeta", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("asks the viewer's JSON path for the document and maps the answer", async () => {
    const fetch = vi.fn(async () =>
      json({ title: "Pumpkin soup", kind: "artifact", status: "draft", updated: "2026-02-01T10:00:00Z", body: "no" }),
    );
    vi.stubGlobal("fetch", fetch);
    expect(await getDocumentMeta("/documents/alex/pumpkin-soup")).toEqual({
      title: "Pumpkin soup",
      kind: "artifact",
      status: "draft",
      updated: "2026-02-01T10:00:00Z",
    });
    // The viewer's own route for the document.
    expect(fetch).toHaveBeenCalledWith("/documents/alex/pumpkin-soup.json", expect.anything());
  });

  it("reads a key that is not a string as empty", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ title: 7, updated: null })));
    expect(await getDocumentMeta("/documents/alex/notes")).toEqual({
      title: "",
      kind: "",
      status: "",
      updated: "",
    });
  });

  // A card and a panel show nothing of a failure, so every failure is null.
  it("gives null for a 404, a body that is not JSON, a failed call, and an abort", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ error: "not found" }, 404)));
    expect(await getDocumentMeta("/documents/alex/notes")).toBeNull();
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>", { status: 200 })));
    expect(await getDocumentMeta("/documents/alex/notes")).toBeNull();
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))));
    expect(await getDocumentMeta("/documents/alex/notes")).toBeNull();
    const abort = Object.assign(new Error("aborted"), { name: "AbortError" });
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(abort)));
    expect(await getDocumentMeta("/documents/alex/notes")).toBeNull();
  });
});

describe("postTurn", () => {
  afterEach(() => vi.unstubAllGlobals());

  function frames(): TurnFrame[] {
    return [];
  }

  it("posts to the viewer's turn route and reads the frames", async () => {
    const fetch = vi.fn(
      async () =>
        new Response('event: delta\ndata: {"text":"Hi"}\n\nevent: done\ndata: {"turn_id":"t","text":"Hi","tools":[]}\n\n', {
          status: 200,
        }),
    );
    vi.stubGlobal("fetch", fetch);
    const seen = frames();
    await postTurn("alex", "hello", (f) => seen.push(f));
    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/chat/alex/turns",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ text: "hello" }) }),
    );
    expect(seen.map((f) => f.type)).toEqual(["delta", "done"]);
  });

  it("encodes the person in the path", async () => {
    const fetch = vi.fn(async () => json({ error: "no" }, 404));
    vi.stubGlobal("fetch", fetch);
    await postTurn("a/b", "x", () => undefined).catch(() => undefined);
    expect((fetch.mock.calls as unknown[][])[0]?.[0]).toBe("/api/v1/chat/a%2Fb/turns");
  });

  it("throws ApiError for a refusal and ConnectionLost when the call fails", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ error: "too many", reason: "rate_limited" }, 429)));
    const err = await postTurn("alex", "x", () => undefined).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).reason).toBe("rate_limited");
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))));
    await expect(postTurn("alex", "x", () => undefined)).rejects.toBeInstanceOf(ConnectionLost);
  });
});

describe("getHistory: pending and files", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("maps the pending turn and the files of a message", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        json({
          messages: [
            {
              id: 3,
              role: "person",
              text: "look",
              status: "ok",
              at: "",
              attachments: [
                { name: "IMG_1.jpg", mime: "image/jpeg", size: 9, url: "/api/v1/files/wiki/attachments/a.jpg" },
                { name: "bill.pdf", mime: "application/pdf", url: "https://elsewhere.test/x" },
                { mime: "image/png" },
              ],
            },
          ],
          nextBefore: null,
          pending: { turnId: "t-4", state: "queued", since: "2026-01-01T10:00:00Z", text: "hi" },
        }),
      ),
    );
    const page = await getHistory("alex");
    expect(page.pending).toEqual({ turnId: "t-4", state: "queued", since: "2026-01-01T10:00:00Z", text: "hi" });
    // A file with no name is dropped, and an address that leaves the viewer is not kept.
    expect(page.messages[0]?.attachments).toEqual([
      { name: "IMG_1.jpg", mime: "image/jpeg", size: 9, url: "/api/v1/files/wiki/attachments/a.jpg" },
      { name: "bill.pdf", mime: "application/pdf" },
    ]);
  });

  it("maps a file that is still in the pipeline as not ready", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        json({
          messages: [
            {
              id: 3,
              role: "person",
              text: "look",
              status: "ok",
              at: "",
              attachments: [{ name: "IMG_1.jpg", mime: "image/jpeg", size: 9, ready: false }],
            },
          ],
          nextBefore: null,
          pending: {
            turnId: "t-4",
            state: "running",
            since: "2026-01-01T10:00:00Z",
            text: "look",
            attachments: [{ name: "IMG_2.jpg", mime: "image/jpeg", size: 11, ready: false }],
          },
        }),
      ),
    );
    const page = await getHistory("alex");
    // A file of the row and a file of the turn in flight: neither has an
    // address, so the message shows a placeholder for it.
    expect(page.messages[0]?.attachments).toEqual([
      { name: "IMG_1.jpg", mime: "image/jpeg", size: 9, ready: false },
    ]);
    expect(page.pending?.attachments).toEqual([
      { name: "IMG_2.jpg", mime: "image/jpeg", size: 11, ready: false },
    ]);
  });

  it("reads a pending turn with no id as none", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ messages: [], pending: { state: "running" } })));
    expect((await getHistory("alex")).pending).toBeNull();
  });
});

describe("postTurn with a file", () => {
  afterEach(() => vi.unstubAllGlobals());
  const photo = new File(["pixels"], "photo.png", { type: "image/png" });

  it("sends the form with XMLHttpRequest, reports the upload, and reads the frames", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const sent = stubXhr((xhr) => {
      setTimeout(() => {
        xhr.uploaded(50, 200);
        xhr.uploaded(200, 200);
        // One frame arrives in two pieces.
        xhr.chunk('event: accepted\ndata: {"turn_id":"t-1"}\n\nevent: stat');
        xhr.chunk('us\ndata: {"state":"queued"}\n\n');
        xhr.chunk('event: done\ndata: {"turn_id":"t-1","text":"ok","tools":[]}\n\n');
        xhr.answer(200);
      }, 0);
    });
    const got: TurnFrame[] = [];
    const progress: number[][] = [];
    await postTurn("alex", "look", (f) => got.push(f), undefined, photo, "notes", {
      onUploadProgress: (loaded, total) => progress.push([loaded, total]),
    });
    expect(fetch).not.toHaveBeenCalled();
    expect(sent[0]).toMatchObject({ method: "POST", url: "/api/v1/chat/alex/turns" });
    expect(progress).toEqual([
      [50, 200],
      [200, 200],
    ]);
    expect(got.map((f) => f.type)).toEqual(["accepted", "status", "done"]);
    expect(got[0]).toEqual({ type: "accepted", turnId: "t-1" });
    expect(got[1]).toEqual({ type: "status", state: "queued" });
  });

  it("throws ApiError for a refusal with the message of the body", async () => {
    stubXhr((xhr) => setTimeout(() => xhr.answer(413, '{"error":"too large","reason":"big"}'), 0));
    const err = await postTurn("alex", "x", () => undefined, undefined, photo).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 413, message: "too large", reason: "big" });
  });

  it("throws ConnectionLost for a network error, and for an end with no final frame", async () => {
    stubXhr((xhr) => setTimeout(() => xhr.fail(), 0));
    await expect(postTurn("alex", "x", () => undefined, undefined, photo)).rejects.toBeInstanceOf(ConnectionLost);
    stubXhr(repliesWith(['event: accepted\ndata: {"turn_id":"t"}\n\n']));
    await expect(postTurn("alex", "x", () => undefined, undefined, photo)).rejects.toBeInstanceOf(ConnectionLost);
  });

  it("aborts the request and throws the AbortError", async () => {
    const sent = stubXhr();
    const controller = new AbortController();
    const result = postTurn("alex", "x", () => undefined, controller.signal, photo);
    controller.abort();
    await expect(result).rejects.toMatchObject({ name: "AbortError" });
    expect(sent[0]?.aborted).toBe(true);
  });
});

describe("the hold", () => {
  afterEach(() => vi.unstubAllGlobals());

  const ROW = { id: "h1", text: "one more", at: "2026-01-01T10:00:00Z" };

  it("lists the hold of the thread, and drops a row with no id", async () => {
    const fetch = vi.fn(async () => json({ held: [ROW, { text: "no id" }, null, 7] }));
    vi.stubGlobal("fetch", fetch);
    expect(await listHeld("alex")).toEqual({ held: [ROW], dropped: [] });
    expect(fetch).toHaveBeenCalledWith("/api/v1/chat/alex/held", expect.anything());
  });

  it("names the workspace of the thread, as the history does", async () => {
    const fetch = vi.fn(async () => json({ held: [] }));
    vi.stubGlobal("fetch", fetch);
    await listHeld("alex", "notes");
    expect(fetch).toHaveBeenCalledWith("/api/v1/chat/alex/held?workspace=notes", expect.anything());
    await dropHeld("alex", "h 1", "notes");
    expect(fetch).toHaveBeenLastCalledWith(
      "/api/v1/chat/alex/held/h%201?workspace=notes",
      expect.objectContaining({ method: "DELETE" }),
    );
  });

  it("holds one message, with the workspace in the body", async () => {
    const fetch = vi.fn(async () => json({ held: [ROW] }));
    vi.stubGlobal("fetch", fetch);
    expect(await addHeld("alex", "one more")).toEqual({ held: [ROW], dropped: [] });
    expect(fetch).toHaveBeenLastCalledWith(
      "/api/v1/chat/alex/held",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ text: "one more" }) }),
    );
    await addHeld("alex", "one more", "notes");
    expect(fetch).toHaveBeenLastCalledWith(
      "/api/v1/chat/alex/held",
      expect.objectContaining({ body: JSON.stringify({ text: "one more", workspace: "notes" }) }),
    );
  });

  it("takes the hold as the text of one turn", async () => {
    const fetch = vi.fn(async () => json({ text: "one more\nand this", held: [ROW] }));
    vi.stubGlobal("fetch", fetch);
    expect(await takeHeld("alex")).toEqual({ text: "one more\nand this", held: [ROW], dropped: [] });
    expect(fetch).toHaveBeenLastCalledWith(
      "/api/v1/chat/alex/held/take",
      expect.objectContaining({ method: "POST", body: "{}" }),
    );
  });

  it("reads a take with no text as nothing to send", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ held: [] })));
    expect(await takeHeld("alex")).toEqual({ text: "", held: [], dropped: [] });
  });

  it("reads the messages the server dropped because they waited too long", async () => {
    const dropped = { id: "h0", text: "all night", at: "2026-01-01T02:00:00Z" };
    vi.stubGlobal("fetch", vi.fn(async () => json({ held: [ROW], dropped: [dropped] })));
    expect(await listHeld("alex")).toEqual({ held: [ROW], dropped: [dropped] });
  });

  it("throws ApiError with the message of a refusal", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ error: "too many messages are waiting" }, 429)));
    await expect(addHeld("alex", "one more")).rejects.toMatchObject({
      status: 429,
      message: "too many messages are waiting",
    });
  });
});

describe("the composer draft", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reads the draft of the thread, and nothing for a body without one", async () => {
    const fetch = vi.fn(async () => json({ text: "half a message", at: "2026-01-01T10:00:00Z" }));
    vi.stubGlobal("fetch", fetch);
    expect(await readDraft("alex")).toBe("half a message");
    expect(fetch).toHaveBeenCalledWith("/api/v1/chat/alex/draft", expect.anything());
    await readDraft("alex", "notes");
    expect(fetch).toHaveBeenLastCalledWith("/api/v1/chat/alex/draft?workspace=notes", expect.anything());
    vi.stubGlobal("fetch", vi.fn(async () => json({})));
    expect(await readDraft("alex")).toBe("");
  });

  it("keeps the draft, with the workspace in the body", async () => {
    const fetch = vi.fn(async () => json({ text: "half a message", at: "2026-01-01T10:00:00Z" }));
    vi.stubGlobal("fetch", fetch);
    expect(await saveDraft("alex", "half a message")).toBe("half a message");
    expect(fetch).toHaveBeenLastCalledWith(
      "/api/v1/chat/alex/draft",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ text: "half a message" }) }),
    );
    await saveDraft("alex", "half a message", "notes");
    expect(fetch).toHaveBeenLastCalledWith(
      "/api/v1/chat/alex/draft",
      expect.objectContaining({ body: JSON.stringify({ text: "half a message", workspace: "notes" }) }),
    );
  });

  it("clears the draft with an empty text", async () => {
    const fetch = vi.fn(async () => json({ text: "", at: "" }));
    vi.stubGlobal("fetch", fetch);
    expect(await saveDraft("alex", "")).toBe("");
    expect(fetch).toHaveBeenLastCalledWith(
      "/api/v1/chat/alex/draft",
      expect.objectContaining({ body: JSON.stringify({ text: "" }) }),
    );
  });
});
