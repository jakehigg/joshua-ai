// The chat socket of one screen: one thread, one socket.
//
// The hook opens the socket of the thread (api/stream.ts) and hands each event
// of it to `onEvent`, which puts the row on screen (store.ts `applyLive`). The
// rows of a turn this screen sent are already on it (useTurn.ts), so an event
// that names this screen is dropped here. An `attachment` event is not a row
// and is never dropped: it says that one file of a message can be served, and
// every screen of the thread, the one that sent the turn too, swaps the
// placeholder of that file for the picture (store.ts `applyReady`). A `status`
// event is not a row either: it is the running charm of the thread, which
// every screen of it shows.
//
// A socket that drops is opened again, after BACKOFF_MS[tries]: the browser
// may have been asleep, or the network away. Every reconnect calls `onMissed`,
// because a row may have arrived while the screen had no socket, and the
// newest history page brings it. `online` tries at once and from the first
// wait again.
//
// `polling` is the fallback: it is true until a socket opens, and true again
// when the viewer refuses the connection or every reconnect has failed. The
// screen then reads the history on a timer, as a browser with no socket does
// (useHistory.ts). Nothing here is required for the chat to work.

import { useEffect, useRef, useState } from "react";
import { clientId, parseLive, socketUrl, type LiveEvent } from "../api/stream";

// How long to wait before each reconnect. After the last one the screen polls.
export const BACKOFF_MS = [500, 1_000, 2_000, 5_000, 10_000];

// The close codes of the reach rule (viewer_api/stream.py): this thread is not
// this person's, so another socket would be refused too.
export const REFUSED = [4401, 4403, 4404, 4422];

export interface Live {
  /** True while the socket carries this thread. */
  connected: boolean;
  /** True while the screen must read the history on a timer instead. */
  polling: boolean;
}

interface Options {
  /** The id of the workspace of the thread; none is the main thread. */
  workspace?: string;
  /** One event of the thread, from another screen. */
  onEvent: (event: LiveEvent) => void;
  /** The socket was away: load the newest page, so no row is missed. */
  onMissed: () => void;
}

export function useLive(person: string, { workspace, onEvent, onMissed }: Options): Live {
  const [connected, setConnected] = useState(false);
  const [polling, setPolling] = useState(true);
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;
  const onMissedRef = useRef(onMissed);
  onMissedRef.current = onMissed;

  useEffect(() => {
    if (typeof WebSocket === "undefined") {
      // A browser with no WebSocket: the screen polls, and nothing else here
      // ever runs.
      setPolling(true);
      return undefined;
    }
    let stopped = false;
    let socket: WebSocket | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let tries = 0;
    // One socket of this thread has opened before, so a new one has missed
    // whatever arrived in between.
    let opened = false;

    const open = () => {
      let next: WebSocket;
      try {
        next = new WebSocket(socketUrl(person, workspace));
      } catch {
        setPolling(true);
        return;
      }
      socket = next;
      next.onopen = () => {
        if (stopped) return;
        tries = 0;
        setConnected(true);
        setPolling(false);
        if (opened) onMissedRef.current();
        opened = true;
      };
      next.onmessage = (frame: MessageEvent) => {
        if (stopped || typeof frame.data !== "string") return;
        const event = parseLive(frame.data);
        if (!event) return;
        // A file that is ready to serve goes to every screen of the thread,
        // this one too: the screen that sent the turn holds a placeholder for
        // that file as well, once the row of the transcript replaced its own
        // message.
        if (event.type === "attachment") {
          onEventRef.current(event);
          return;
        }
        // The running charm of the thread: a long job of this workspace has
        // started or ended (api/stream.ts). It is no row, and every screen of
        // the thread shows it, the one that wrote the turn too.
        if (event.type === "status") {
          onEventRef.current(event);
          return;
        }
        // `open` and `ping` carry no row, and the rows of this screen's own
        // turn are on it already.
        if (event.row === null) return;
        if (event.client !== "" && event.client === clientId()) return;
        onEventRef.current(event);
      };
      next.onclose = (closed: CloseEvent) => {
        if (stopped || socket !== next) return;
        socket = null;
        setConnected(false);
        if (REFUSED.includes(closed.code)) {
          setPolling(true);
          return;
        }
        const wait = BACKOFF_MS[tries];
        if (wait === undefined) {
          setPolling(true);
          return;
        }
        tries += 1;
        timer = setTimeout(open, wait);
      };
    };

    open();
    // A phone that was asleep, or a network that is back: the socket is worth
    // another try at once, whatever the waits before it did.
    const again = () => {
      if (stopped || socket !== null) return;
      clearTimeout(timer);
      tries = 0;
      open();
    };
    window.addEventListener("online", again);
    return () => {
      stopped = true;
      clearTimeout(timer);
      window.removeEventListener("online", again);
      socket?.close();
      socket = null;
    };
  }, [person, workspace]);

  return { connected, polling };
}
