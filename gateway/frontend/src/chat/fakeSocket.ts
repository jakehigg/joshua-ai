// A stand-in for WebSocket in the tests of the chat socket. It records what
// was opened and lets a test drive it: open() is the handshake, send() is one
// event the viewer pushed, drop() is a connection that broke (or a refusal,
// with its close code), and closedByScreen says the screen closed it itself.

import { EVENT_VERSION } from "../api/stream";

export class FakeSocket {
  static opened: FakeSocket[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((frame: MessageEvent) => void) | null = null;
  onclose: ((closed: CloseEvent) => void) | null = null;
  closedByScreen = false;

  constructor(readonly url: string) {
    FakeSocket.opened.push(this);
  }

  open(): void {
    this.onopen?.();
  }

  send(event: Record<string, unknown>): void {
    this.onmessage?.({ data: JSON.stringify({ v: EVENT_VERSION, ...event }) } as MessageEvent);
  }

  drop(code = 1006): void {
    this.onclose?.({ code } as CloseEvent);
  }

  close(): void {
    this.closedByScreen = true;
  }

  static last(): FakeSocket {
    return FakeSocket.opened[FakeSocket.opened.length - 1] as FakeSocket;
  }
}
