/**
 * The chat socket of one thread: the new rows, as they arrive.
 *
 * `GET /api/v1/chat/<person>/stream` is a WebSocket. The viewer pushes each
 * new row of the thread down it — the message another person wrote and
 * Joshua's answer chunk by chunk — so a shared workspace shows a message with
 * no reload and no poll. The credential is the session cookie of the page, as
 * on every other route. `docs/contracts.md` has the event shape;
 * `chat/useLive.ts` holds the socket and `chat/store.ts` puts a row on screen.
 *
 * A row of an event is a history row without its id: the transcript gives the
 * id, and this socket never waits for it.
 */

import { API_BASE, runningOf, type Running } from "./client";

/** The version of the event shape. An event of another version is ignored. */
export const EVENT_VERSION = 1;

/** The header a turn carries: the id of the screen that sent it. */
export const CLIENT_HEADER = "X-Joshua-Client";

/** One row of an event, in the shape of a history row without its id. */
export interface LiveRow {
  role: "person" | "joshua" | "system";
  text: string;
  status: "ok" | "failed";
  at: string;
  turnId?: string;
  /** The name of the person who wrote a row of a shared workspace thread. */
  who?: string;
  tools?: string[];
  /** On an `error` event: what went wrong, for the person. */
  error?: string;
}

/**
 * One file of a message that is ready to serve, on an `attachment` event.
 * `messageId` is the transcript row it belongs to and `attachmentId` its place
 * in that row, counted from 0, so the screen knows which placeholder becomes
 * the picture (`chat/store.ts` `applyReady`).
 */
export interface LiveFile {
  messageId: number;
  attachmentId: number;
  name: string;
  mime: string;
  size?: number;
  url: string;
}

/**
 * The kinds of event. `open` comes once, `ping` keeps the line open, and
 * neither carries a row. `message` is the person's row, `delta` one chunk of
 * Joshua's answer, `done` the answer as the transcript has it, and `error` the
 * turn that failed. `attachment` carries no row: it says that one file of a
 * message is filed and can be served, and names its address. `status` carries
 * no row either: it is the running charm of a workspace thread, as `running`,
 * and `running` is null once no long job of the workspace runs.
 */
export type LiveType =
  | "open"
  | "ping"
  | "message"
  | "delta"
  | "done"
  | "error"
  | "attachment"
  | "status";

const TYPES: LiveType[] = [
  "open",
  "ping",
  "message",
  "delta",
  "done",
  "error",
  "attachment",
  "status",
];

/** One event of the chat socket. */
export interface LiveEvent {
  type: LiveType;
  /** The person whose thread it is. */
  chat: string;
  /** The id of the workspace, or null for the main thread of the person. */
  workspace: string | null;
  turnId: string;
  /** The screen that sent the turn, or "" when it named none. */
  client: string;
  row: LiveRow | null;
  /** On an `attachment` event: the file that is ready to serve. */
  file?: LiveFile;
  /**
   * On a `status` event: the running charm of the thread, or null once the
   * last long job of the workspace has ended.
   */
  running?: Running | null;
}

let id = "";

/**
 * The id of this screen. A turn carries it (`CLIENT_HEADER`) and each event of
 * that turn names it, so the screen that wrote the turn knows its own rows and
 * shows them once. crypto.randomUUID needs a secure context, and this app runs
 * on plain HTTP on a private network too, so the id does not use it.
 */
export function clientId(): string {
  if (id === "") {
    id = `c-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  }
  return id;
}

/** The address of the socket of one thread. */
export function socketUrl(person: string, workspace?: string): string {
  const scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
  const path = `${API_BASE}/chat/${encodeURIComponent(person)}/stream`;
  const query = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  return `${scheme}//${window.location.host}${path}${query}`;
}

function str(body: Record<string, unknown>, key: string): string {
  return typeof body[key] === "string" ? (body[key] as string) : "";
}

function liveRow(value: unknown): LiveRow | null {
  if (!value || typeof value !== "object") return null;
  const body = value as Record<string, unknown>;
  const role = str(body, "role");
  const row: LiveRow = {
    role: role === "person" || role === "system" ? role : "joshua",
    text: str(body, "text"),
    status: body.status === "failed" ? "failed" : "ok",
    at: str(body, "at"),
  };
  if (str(body, "turnId")) row.turnId = str(body, "turnId");
  if (str(body, "who")) row.who = str(body, "who");
  if (str(body, "error")) row.error = str(body, "error");
  if (Array.isArray(body.tools)) {
    row.tools = body.tools.filter((name): name is string => typeof name === "string");
  }
  return row;
}

function liveFile(value: unknown): LiveFile | null {
  if (!value || typeof value !== "object") return null;
  const body = value as Record<string, unknown>;
  const url = str(body, "url");
  if (typeof body.messageId !== "number" || typeof body.attachmentId !== "number") return null;
  if (!url.startsWith("/")) return null;
  return {
    messageId: body.messageId,
    attachmentId: body.attachmentId,
    name: str(body, "name"),
    mime: str(body, "mime") || "application/octet-stream",
    ...(typeof body.size === "number" ? { size: body.size } : {}),
    url,
  };
}

/**
 * One frame of the socket as an event, or null for a frame this screen does
 * not read: text that is not JSON, another version of the shape, a type that
 * is not in `TYPES`, or an `attachment` that names no file it can serve.
 */
export function parseLive(data: string): LiveEvent | null {
  let body: Record<string, unknown>;
  try {
    const parsed: unknown = JSON.parse(data);
    if (!parsed || typeof parsed !== "object") return null;
    body = parsed as Record<string, unknown>;
  } catch {
    return null;
  }
  if (body.v !== EVENT_VERSION) return null;
  const type = TYPES.find((known) => known === body.type);
  if (!type) return null;
  const file = type === "attachment" ? liveFile(body.file) : null;
  if (type === "attachment" && file === null) return null;
  return {
    type,
    chat: str(body, "chat"),
    workspace: typeof body.workspace === "string" ? body.workspace : null,
    turnId: str(body, "turnId"),
    client: str(body, "client"),
    row: liveRow(body.row),
    ...(file ? { file } : {}),
    // A `status` event always carries the charm, and null is the charm that
    // has gone, so the key is on the event whatever its value.
    ...(type === "status" ? { running: runningOf(body.running) } : {}),
  };
}
