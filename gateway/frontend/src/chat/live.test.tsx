import { act, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Workspace } from "../api/workspaces";
import { WorkspacePage } from "./ChatPage";
import { FakeSocket } from "./fakeSocket";
import { LIVE_MS } from "./useHistory";

// The thread of a shared workspace, where two people write: the rows of the
// other person arrive on the chat socket, and the screen reads the history on
// a timer only while the socket is not there.

const FUTURE = { v7_startTransition: true, v7_relativeSplatPath: true } as const;

type File = { name: string; mime: string; url?: string; ready?: boolean };
type Row = {
  id: number;
  role: "person" | "joshua";
  text: string;
  who?: string;
  turnId?: string;
  attachments?: File[];
};

const SHARED: Workspace = {
  id: "w1",
  slug: "thanksgiving",
  title: "Thanksgiving",
  owner: "alex",
  goal: "Feed eleven people",
  notes: "",
  notes_url: "/documents/shared/ws-thanksgiving-notes",
  servers: [],
  model: null,
  notify: "none",
  style: "none",
  status: "active",
  shared: true,
  members: ["mia"],
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

// The viewer's routes for this screen. `list` is the transcript as it stands
// at the time of the call, so a test can add a row to it, and `pending` the
// turn Joshua has not finished.
function backend(list: () => Row[], pending: () => unknown = () => null) {
  const fetch = vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "http://test");
    if (url.pathname === "/api/v1/session")
      return json({ person: { id: "mia", name: "Mia", role: "member" }, sections: [] });
    if (url.pathname === "/api/v1/workspaces/shared%2Fthanksgiving") return json(SHARED);
    if (url.pathname === "/api/v1/workspaces") return json({ workspaces: [] });
    if (url.pathname === "/api/v1/workspaces/w1/items") return json({ items: [] });
    if (url.pathname === "/api/v1/chat/mia/history")
      return json({
        messages: list().map((r) => ({ status: "ok", at: "2026-01-01T10:00:00Z", ...r })),
        nextBefore: null,
        pending: pending(),
      });
    return json({ error: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetch);
  const historyCalls = () =>
    fetch.mock.calls.filter(([input]) => String(input).includes("/history")).length;
  return { historyCalls };
}

function event(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    type: "message",
    chat: "mia",
    workspace: "w1",
    turnId: "t-2",
    client: "",
    row: { role: "person", text: "", status: "ok", at: "2026-01-01T10:00:02Z" },
    ...extra,
  };
}

const advance = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

function open() {
  render(
    <MemoryRouter initialEntries={["/chat/w/shared/thanksgiving"]} future={FUTURE}>
      <Routes>
        <Route path="/chat/w/:space/:slug" element={<WorkspacePage />} />
      </Routes>
    </MemoryRouter>,
  );
  return advance(10);
}

describe("a shared workspace thread on the chat socket", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
    FakeSocket.opened = [];
    vi.stubGlobal("WebSocket", FakeSocket);
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("shows the message of the other person with no call of its own", async () => {
    const { historyCalls } = backend(() => [{ id: 1, role: "person", text: "I'll bring pie", who: "Mia" }]);
    await open();
    expect(screen.getByText("I'll bring pie")).toBeTruthy();
    expect(FakeSocket.last().url).toBe(
      "ws://localhost:3000/api/v1/chat/mia/stream?workspace=w1",
    );
    await act(async () => FakeSocket.last().open());
    const calls = historyCalls();

    await act(async () =>
      FakeSocket.last().send(
        event({ row: { role: "person", text: "the oven is mine", status: "ok", at: "2026-01-01T10:00:02Z", who: "Alex" } }),
      ),
    );
    const other = screen.getByText("the oven is mine").closest("article");
    expect(other?.className).toBe("msg msg-person msg-other");
    // The socket carries the thread, so the screen reads no history page.
    await advance(LIVE_MS * 3);
    expect(historyCalls()).toBe(calls);
  });

  it("shows the answer of the other person's turn chunk by chunk", async () => {
    const list: Row[] = [{ id: 1, role: "person", text: "I'll bring pie", who: "Mia" }];
    const { historyCalls } = backend(() => list);
    await open();
    await act(async () => FakeSocket.last().open());
    const calls = historyCalls();
    const answer = (text: string) => ({ role: "joshua", text, status: "ok", at: "2026-01-01T10:00:03Z" });

    await act(async () => FakeSocket.last().send(event({ type: "delta", row: answer("Eleven ") })));
    expect(screen.getByText("Eleven")).toBeTruthy();
    await act(async () => FakeSocket.last().send(event({ type: "delta", row: answer("plates.") })));
    expect(screen.getByText("Eleven plates.")).toBeTruthy();

    // The turn is over: it is in the transcript, and the page brings the row.
    list.push({ id: 2, role: "joshua", text: "Eleven plates.", turnId: "t-2" });
    await act(async () =>
      FakeSocket.last().send(event({ type: "done", row: answer("Eleven plates.") })),
    );
    await advance(10);
    expect(historyCalls()).toBe(calls + 1);
    expect(screen.getAllByText("Eleven plates.")).toHaveLength(1);
  });

  it("swaps the placeholder of a file for the picture when the pipeline is done", async () => {
    const url = "/api/v1/files/wiki/attachments/2026/11/plant-b1c2.jpg";
    const list: Row[] = [];
    // The turn is in flight: its file is still in the pipeline, so it has no
    // address and the message shows a placeholder for it.
    let pending: unknown = {
      turnId: "t-2",
      state: "running",
      since: "2026-01-01T10:00:00Z",
      text: "look",
      attachments: [{ name: "IMG_1.jpg", mime: "image/jpeg", ready: false }],
    };
    backend(
      () => list,
      () => pending,
    );
    await open();
    await act(async () => FakeSocket.last().open());
    expect(document.querySelector(".thumb-box.waiting")).not.toBeNull();
    expect(document.querySelector(".msg-media img")).toBeNull();

    // The file is filed and can be served: the row of the transcript names it.
    list.push({
      id: 1,
      role: "person",
      text: "look",
      who: "Mia",
      turnId: "t-2",
      attachments: [{ name: "IMG_1.jpg", mime: "image/jpeg", url, ready: true }],
    });
    pending = null;
    await act(async () =>
      FakeSocket.last().send(
        event({
          type: "attachment",
          row: null,
          file: { messageId: 1, attachmentId: 0, name: "IMG_1.jpg", mime: "image/jpeg", url },
        }),
      ),
    );
    await advance(10);
    expect(screen.getByAltText("IMG_1.jpg").getAttribute("src")).toBe(url);
  });

  it("reads the history on a timer when the socket is refused", async () => {
    const list: Row[] = [{ id: 1, role: "person", text: "I'll bring pie", who: "Mia" }];
    const { historyCalls } = backend(() => list);
    await open();
    const calls = historyCalls();
    // 4403: the reach rule of the thread (viewer_api/stream.py). A socket
    // that no proxy lets through drops the same way, with 1006.
    await act(async () => FakeSocket.last().drop(4403));

    list.push({ id: 2, role: "person", text: "the oven is mine", who: "Alex" });
    await advance(LIVE_MS);
    expect(historyCalls()).toBe(calls + 1);
    expect(screen.getByText("the oven is mine")).toBeTruthy();
    // And it keeps reading it, as the chat does in a browser with no socket.
    await advance(LIVE_MS);
    expect(historyCalls()).toBe(calls + 2);
    expect(FakeSocket.opened).toHaveLength(1);
  });
});
