import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { EVENT_VERSION, clientId } from "../api/stream";
import { FakeSocket } from "./fakeSocket";
import { BACKOFF_MS, useLive } from "./useLive";

const last = () => FakeSocket.last();
const advance = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

function event(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    type: "message",
    chat: "alex",
    workspace: "w-1",
    turnId: "t-1",
    client: "",
    row: { role: "person", text: "hi", status: "ok", at: "2026-11-20T10:00:00Z" },
    ...extra,
  };
}

function mount() {
  const onEvent = vi.fn();
  const onMissed = vi.fn();
  const hook = renderHook(() => useLive("alex", { workspace: "w-1", onEvent, onMissed }));
  return { hook, onEvent, onMissed };
}

describe("the chat socket of a screen", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    FakeSocket.opened = [];
    vi.stubGlobal("WebSocket", FakeSocket);
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("opens the socket of the thread and stops polling", async () => {
    const { hook } = mount();
    expect(last().url).toBe("ws://localhost:3000/api/v1/chat/alex/stream?workspace=w-1");
    // Until it is open the screen reads the history, as it always did.
    expect(hook.result.current).toEqual({ connected: false, polling: true });
    await act(async () => last().open());
    expect(hook.result.current).toEqual({ connected: true, polling: false });
  });

  it("hands the rows of another screen on, and drops its own", async () => {
    const { onEvent } = mount();
    await act(async () => last().open());
    act(() => last().send(event()));
    expect(onEvent).toHaveBeenCalledTimes(1);
    expect(onEvent.mock.calls[0]?.[0]).toMatchObject({ type: "message", turnId: "t-1" });
    // This screen shows the rows of its own turn already (useTurn.ts).
    act(() => last().send(event({ client: clientId() })));
    // `open` and `ping` carry no row, and a frame of another shape is nothing.
    act(() => last().send(event({ type: "ping", row: null })));
    act(() => last().send(event({ v: EVENT_VERSION + 1 })));
    expect(onEvent).toHaveBeenCalledTimes(1);
  });

  it("hands on a file that is ready, to the screen that sent the turn too", async () => {
    const { onEvent } = mount();
    await act(async () => last().open());
    const file = {
      messageId: 12,
      attachmentId: 0,
      name: "IMG_1.jpg",
      mime: "image/jpeg",
      url: "/api/v1/files/wiki/attachments/2026/11/a-b1c2.jpg",
    };
    act(() => last().send(event({ type: "attachment", client: clientId(), row: null, file })));
    expect(onEvent).toHaveBeenCalledTimes(1);
    expect(onEvent.mock.calls[0]?.[0]).toMatchObject({ type: "attachment", file });
  });

  it("opens the socket again, and loads the rows it missed", async () => {
    const { hook, onMissed } = mount();
    await act(async () => last().open());
    const first = last();
    await act(async () => first.drop());
    expect(hook.result.current.connected).toBe(false);
    // The screen keeps the socket's word for the length of the backoff: it
    // polls only once every reconnect has failed.
    expect(hook.result.current.polling).toBe(false);
    expect(FakeSocket.opened).toHaveLength(1);
    await advance(BACKOFF_MS[0] as number);
    expect(FakeSocket.opened).toHaveLength(2);
    await act(async () => last().open());
    expect(hook.result.current).toEqual({ connected: true, polling: false });
    // The rows of the time it was away are in the transcript.
    expect(onMissed).toHaveBeenCalledTimes(1);
  });

  it("waits longer each time, and polls when no reconnect opens", async () => {
    const { hook } = mount();
    await act(async () => last().open());
    for (const wait of BACKOFF_MS) {
      await act(async () => last().drop());
      await advance(wait - 1);
      const before = FakeSocket.opened.length;
      await advance(1);
      expect(FakeSocket.opened.length).toBe(before + 1);
    }
    // The last wait is spent: the screen falls back to the history.
    await act(async () => last().drop());
    expect(hook.result.current).toEqual({ connected: false, polling: true });
    await advance(60_000);
    expect(FakeSocket.opened).toHaveLength(BACKOFF_MS.length + 1);
  });

  it("tries again at once when the network is back", async () => {
    const { hook } = mount();
    await act(async () => last().open());
    await act(async () => last().drop());
    await act(async () => {
      window.dispatchEvent(new Event("online"));
    });
    expect(FakeSocket.opened).toHaveLength(2);
    await act(async () => last().open());
    expect(hook.result.current.connected).toBe(true);
  });

  it("polls when the viewer refuses the connection, and tries no more", async () => {
    const { hook } = mount();
    // 4403: the reach rule of the thread (viewer_api/stream.py).
    await act(async () => last().drop(4403));
    expect(hook.result.current).toEqual({ connected: false, polling: true });
    await advance(60_000);
    expect(FakeSocket.opened).toHaveLength(1);
  });

  it("polls when the socket cannot be opened at all", async () => {
    vi.stubGlobal(
      "WebSocket",
      class {
        constructor() {
          throw new Error("no socket here");
        }
      },
    );
    const { hook } = mount();
    expect(hook.result.current).toEqual({ connected: false, polling: true });
  });

  it("polls in a browser that has no WebSocket", () => {
    vi.stubGlobal("WebSocket", undefined);
    const { hook } = mount();
    expect(hook.result.current).toEqual({ connected: false, polling: true });
  });

  it("closes the socket when the screen goes", async () => {
    const { hook } = mount();
    await act(async () => last().open());
    const socket = last();
    hook.unmount();
    expect(socket.closedByScreen).toBe(true);
    await advance(60_000);
    expect(FakeSocket.opened).toHaveLength(1);
  });
});
