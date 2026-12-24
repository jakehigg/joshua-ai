/**
 * The JSON API of the viewer: every route is under `/api/v1/`.
 *
 * A call carries the cookies of the page (`same-origin`), because the viewer
 * signs a person in with one signed session cookie, which the sign-in page
 * gets from `POST /api/v1/session/sign-in`. A status that is not 2xx throws
 * an `ApiError`, which carries the status and the `error` string of the
 * body, so a page shows what the viewer said. A 401 is the one every page
 * shares: nobody is signed in, and the app sends the browser to `/sign-in`.
 */

import { SseParser } from "./sse";
import { CLIENT_HEADER, clientId } from "./stream";

/** The base of every JSON route of the viewer. */
export const API_BASE = "/api/v1";

/** A person of the instance, as every JSON route of the viewer sends them. */
export interface Person {
  id: string;
  name: string;
  role: string;
}

export class ApiError extends Error {
  readonly status: number;
  /** The `reason` of a refusal that came from channels, when the body has one. */
  readonly reason: string | undefined;
  /** The `detail` of a refusal, as a sentence for the screen, when the body has one. */
  readonly detail: string | undefined;

  constructor(status: number, message: string, reason?: string, detail?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.reason = reason;
    this.detail = detail;
  }
}

// The `detail` of a refused call as one line. Core sends a sentence, or the
// list of a body that does not validate: each item gives the field and the
// problem.
function detailOf(detail: unknown): string | undefined {
  if (typeof detail === "string" && detail.trim() !== "") {
    return detail;
  }
  if (Array.isArray(detail)) {
    const lines = detail
      .map((item: unknown) => {
        if (!item || typeof item !== "object") return "";
        const { loc, msg } = item as { loc?: unknown; msg?: unknown };
        if (typeof msg !== "string") return "";
        const field = Array.isArray(loc) ? loc.filter((p) => p !== "body").join(".") : "";
        return field ? `${field}: ${msg}` : msg;
      })
      .filter((line) => line !== "");
    return lines.length > 0 ? lines.join("; ") : undefined;
  }
  return undefined;
}

/**
 * The text to show for an error: the `detail` of a refused call when it has
 * one, else its message, else `fallback`.
 */
export function errorText(err: unknown, fallback: string): string {
  if (err instanceof ApiError && err.detail) {
    return err.detail;
  }
  return err instanceof Error ? err.message : fallback;
}

// The error of a refused call: the `error`, `reason` and `detail` of a JSON
// body, else the status alone.
function apiErrorOf(status: number, body: unknown): ApiError {
  let message = `the viewer answered ${status}`;
  let reason: string | undefined;
  let detail: string | undefined;
  if (body && typeof body === "object") {
    const { error, reason: why, detail: more } = body as {
      error?: unknown;
      reason?: unknown;
      detail?: unknown;
    };
    if (typeof error === "string") {
      message = error;
    }
    if (typeof why === "string") {
      reason = why;
    }
    detail = detailOf(more);
  }
  return new ApiError(status, message, reason, detail);
}

async function readError(response: Response): Promise<ApiError> {
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    // The body is not JSON: the status is all there is to say.
  }
  return apiErrorOf(response.status, body);
}

async function send<T>(path: string, init: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    credentials: "same-origin",
    ...init,
  });
  if (!response.ok) {
    throw await readError(response);
  }
  return (await response.json()) as T;
}

/** Read one JSON route: `getJson<Session>("/session")`. */
export function getJson<T>(path: string): Promise<T> {
  return send<T>(path, { method: "GET", headers: { Accept: "application/json" } });
}

/** Write one JSON route. */
export function postJson<T>(path: string, body: unknown): Promise<T> {
  return send<T>(path, {
    method: "POST",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

/** Change one thing with a JSON body. */
export function patchJson<T>(path: string, body: unknown): Promise<T> {
  return send<T>(path, {
    method: "PATCH",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

/**
 * Remove one thing. A route that names what to remove in a body, as the push
 * subscription of this browser does, takes it in `body`.
 */
export function deleteJson<T>(path: string, body?: unknown): Promise<T> {
  return send<T>(path, {
    method: "DELETE",
    headers: {
      Accept: "application/json",
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
}

// The chat calls: one turn, and the history of a conversation.

// The connection failed before the answer, or broke during the stream.
export class ConnectionLost extends Error {
  constructor(message = "the connection was lost") {
    super(message);
    this.name = "ConnectionLost";
  }
}

// One transcript row, as the backend maps it.
export interface HistoryMessage {
  id: number;
  role: "person" | "joshua" | "system";
  text: string;
  status: "ok" | "failed";
  at: string;
  turnId?: string;
  tools?: string[];
  // A person row that was sent with Brief on, in the days of voice; the
  // route removed the marker.
  spoken?: boolean;
  // The name of the person who wrote a row of a shared workspace thread.
  who?: string;
  // The files the person sent with the message. `url` is missing when the
  // viewer cannot serve the file to this person.
  attachments?: FileRef[];
}

// One file of a message, as the backend maps it. `ready` is false while the
// file is still in the pipeline: it has no address yet, and the message shows
// a placeholder of the size of a thumbnail until the chat socket names it
// (api/stream.ts).
export interface FileRef {
  name: string;
  mime: string;
  size?: number;
  url?: string;
  ready?: boolean;
}

// The turn that Joshua has accepted and not finished, as the history route
// says it: waiting for another turn of the conversation, or running.
export interface Pending {
  turnId: string;
  state: "queued" | "running";
  since: string;
  // The message of the person, or "" for a turn that is not from a person.
  text: string;
  // The files of the message, while they are still in the pipeline: each one
  // has its name, its type and its size, and no address.
  attachments?: FileRef[];
}

// The running charm of a workspace thread: one long job of that workspace has
// started and has not ended, so the person waits on Joshua
// (core/joshua_core/workspace_jobs.py). `label` is the one line the charm
// says, and `since` is when the oldest job behind it started. It carries no
// kind of job and no count: several jobs at once are one charm, and the end of
// the last one takes it away.
export interface Running {
  label: string;
  since: string;
}

// One message of the hold: written while a turn of the thread still ran, and
// waiting on the server to go with the next turn.
export interface Held {
  id: string;
  text: string;
  at: string;
  // The files that came with the message. The server keeps them: a held
  // message names them, and the next turn carries them.
  attachments?: FileRef[];
}

// The hold of one thread, as every hold call answers it: the messages that
// wait, and the ones the server dropped because they waited past its limit.
// A dropped message is reported once, to the screen that asks next.
export interface HoldState {
  held: Held[];
  dropped: Held[];
}

// One page, oldest first. `nextBefore` is the cursor of the page before, or null.
export interface HistoryPage {
  messages: HistoryMessage[];
  nextBefore: number | null;
  pending: Pending | null;
  // The running charm of a workspace thread, or null. Another thread has null.
  running: Running | null;
}

export type TurnFrame =
  | { type: "accepted"; turnId: string }
  | { type: "status"; state: "queued" | "running" }
  | { type: "delta"; text: string }
  // `timedOut` is a turn that ran past its time limit: its text names the
  // limit, and the message of the person waits in the hold as a dropped one.
  | { type: "done"; turnId: string; text: string; tools: unknown[]; timedOut: boolean }
  | { type: "error"; message: string }
  | { type: "other"; event: string; data: string };

function base(person: string): string {
  return `${API_BASE}/chat/${encodeURIComponent(person)}`;
}

// The abort error comes from the platform's fetch; test it by name, since
// a test environment can have more than one DOMException class.
function isAbort(err: unknown): boolean {
  return !!err && typeof err === "object" && (err as { name?: unknown }).name === "AbortError";
}

function parseFrame(event: string, data: string): TurnFrame {
  let body: Record<string, unknown> = {};
  try {
    const parsed: unknown = JSON.parse(data);
    if (parsed && typeof parsed === "object") body = parsed as Record<string, unknown>;
  } catch {
    return { type: "other", event, data };
  }
  const str = (key: string) => (typeof body[key] === "string" ? (body[key] as string) : "");
  switch (event) {
    case "accepted":
      return { type: "accepted", turnId: str("turn_id") };
    case "status":
      return { type: "status", state: body.state === "queued" ? "queued" : "running" };
    case "delta":
      return { type: "delta", text: str("text") };
    case "done":
      return {
        type: "done",
        turnId: str("turn_id"),
        text: str("text"),
        tools: Array.isArray(body.tools) ? body.tools : [],
        timedOut: body.timed_out === true,
      };
    case "error":
      return { type: "error", message: str("message") || "Joshua could not finish the answer" };
    default:
      return { type: "other", event, data };
  }
}

// The body of one turn: JSON, or multipart when a file comes with it. The
// browser sets the multipart Content-Type itself, with its boundary. Every
// turn names the screen that sent it (`CLIENT_HEADER`), so the chat socket of
// that screen knows the rows it already shows (api/stream.ts).
function turnBody(
  text: string,
  file?: File | null,
  workspace?: string,
  heldTake?: string,
): RequestInit {
  if (!file) {
    return {
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
        [CLIENT_HEADER]: clientId(),
      },
      body: JSON.stringify({
        text,
        ...(workspace ? { workspace } : {}),
        ...(heldTake ? { heldTake } : {}),
      }),
    };
  }
  const form = new FormData();
  form.append("text", text);
  if (workspace) form.append("workspace", workspace);
  if (heldTake) form.append("heldTake", heldTake);
  form.append("file", file);
  return { headers: { Accept: "text/event-stream", [CLIENT_HEADER]: clientId() }, body: form };
}

// What the caller hears while a turn goes out.
export interface TurnHooks {
  // Bytes of the request that have gone out. Only a turn with a file reports.
  onUploadProgress?: (loaded: number, total: number) => void;
  // Bytes arrived or went out: a frame, or the keepalive comment between frames.
  // A caller that sees none for a long time knows the connection is dead.
  onActivity?: () => void;
}

// Reads the frames of one answer. `final` is true after a `done` or an
// `error` frame.
class FrameReader {
  final = false;
  private readonly parser = new SseParser();
  constructor(private readonly onFrame: (frame: TurnFrame) => void) {}

  feed(text: string): void {
    this.handle(this.parser.feed(text));
  }

  finish(rest = ""): void {
    this.handle(this.parser.feed(rest).concat(this.parser.flush()));
  }

  private handle(frames: { event: string; data: string }[]): void {
    for (const { event, data } of frames) {
      const frame = parseFrame(event, data);
      this.onFrame(frame);
      if (frame.type === "done" || frame.type === "error") this.final = true;
    }
  }
}

// A turn with a file goes out with XMLHttpRequest, because only it reports how
// much of the upload has gone out, and Safari cannot stream a request body
// with fetch. The answer is the same event stream: `onprogress` gives the text
// that has arrived so far.
function postTurnXhr(
  url: string,
  body: FormData,
  reader: FrameReader,
  signal: AbortSignal | undefined,
  hooks: TurnHooks,
): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    let seen = 0;
    const pull = () => {
      const text = xhr.responseText;
      if (text.length > seen) {
        const chunk = text.slice(seen);
        seen = text.length;
        reader.feed(chunk);
      }
    };
    const abort = () => {
      xhr.abort();
      reject(new DOMException("The turn was stopped", "AbortError"));
    };
    if (signal?.aborted) {
      abort();
      return;
    }
    signal?.addEventListener("abort", abort, { once: true });
    const settled = () => signal?.removeEventListener("abort", abort);
    xhr.open("POST", url);
    xhr.setRequestHeader("Accept", "text/event-stream");
    xhr.setRequestHeader(CLIENT_HEADER, clientId());
    xhr.upload.onprogress = (e) => {
      hooks.onActivity?.();
      if (e.lengthComputable) hooks.onUploadProgress?.(e.loaded, e.total);
    };
    xhr.onprogress = () => {
      hooks.onActivity?.();
      if (xhr.status >= 200 && xhr.status < 300) pull();
    };
    xhr.onerror = xhr.ontimeout = () => {
      settled();
      reject(new ConnectionLost(seen === 0 ? "Joshua could not be reached" : undefined));
    };
    xhr.onload = () => {
      settled();
      if (xhr.status < 200 || xhr.status >= 300) {
        let parsed: unknown;
        try {
          parsed = JSON.parse(xhr.responseText);
        } catch {
          // The body is not JSON: the status is all there is to say.
        }
        reject(apiErrorOf(xhr.status, parsed));
        return;
      }
      pull();
      reader.finish();
      if (reader.final) resolve();
      else reject(new ConnectionLost());
    };
    xhr.send(body);
  });
}

// Sends one turn and calls `onFrame` for each frame of the answer.
// Resolves after a `done` or an `error` frame. Throws ApiError for a non-2xx
// answer and ConnectionLost when the stream fails or ends with no final
// frame. An abort through `signal` throws the AbortError unchanged.
// `file` is one photo or one PDF; it makes the request multipart, and
// `hooks.onUploadProgress` hears how much of it has gone out.
// `workspace` goes in the body as a `workspace` field. The turn then runs in
// that workspace; without it, in the main thread. The viewer sends the id of
// the workspace: the routes take a ref as well, and a ref may name another
// workspace later (api/workspaces.ts).
// `heldTake` is the ticket of a hold take: the turn carries the files of the
// messages that waited. The page sends the ticket and never a stored path.
export async function postTurn(
  person: string,
  text: string,
  onFrame: (frame: TurnFrame) => void,
  signal?: AbortSignal,
  file?: File | null,
  workspace?: string,
  hooks: TurnHooks = {},
  heldTake?: string,
): Promise<void> {
  const url = `${base(person)}/turns`;
  const reader = new FrameReader(onFrame);
  const init = turnBody(text, file, workspace, heldTake);
  if (file) return postTurnXhr(url, init.body as FormData, reader, signal, hooks);

  let response: Response;
  try {
    response = await fetch(url, { method: "POST", ...init, signal });
  } catch (err) {
    if (isAbort(err)) throw err;
    throw new ConnectionLost("Joshua could not be reached");
  }
  if (!response.ok) throw await readError(response);
  if (!response.body) throw new ConnectionLost();

  const stream = response.body.getReader();
  const decoder = new TextDecoder();
  try {
    for (;;) {
      const { done, value } = await stream.read();
      if (done) break;
      hooks.onActivity?.();
      reader.feed(decoder.decode(value, { stream: true }));
      if (reader.final) break;
    }
    if (!reader.final) reader.finish(decoder.decode());
  } catch (err) {
    if (isAbort(err)) throw err;
    throw new ConnectionLost();
  } finally {
    if (reader.final) stream.cancel().catch(() => undefined);
  }
  if (!reader.final) throw new ConnectionLost();
}

function fileRefs(raw: unknown): FileRef[] {
  const files: FileRef[] = [];
  for (const item of Array.isArray(raw) ? raw : []) {
    if (!item || typeof item !== "object") continue;
    const f = item as Record<string, unknown>;
    if (typeof f.name !== "string") continue;
    files.push({
      name: f.name,
      mime: typeof f.mime === "string" ? f.mime : "application/octet-stream",
      ...(typeof f.size === "number" ? { size: f.size } : {}),
      ...(typeof f.url === "string" && f.url.startsWith("/") ? { url: f.url } : {}),
      ...(f.ready === false ? { ready: false } : {}),
    });
  }
  return files;
}

function pendingOf(raw: unknown): Pending | null {
  if (!raw || typeof raw !== "object") return null;
  const p = raw as Record<string, unknown>;
  if (typeof p.turnId !== "string") return null;
  const files = fileRefs(p.attachments);
  return {
    turnId: p.turnId,
    state: p.state === "queued" ? "queued" : "running",
    since: typeof p.since === "string" ? p.since : "",
    text: typeof p.text === "string" ? p.text : "",
    ...(files.length > 0 ? { attachments: files } : {}),
  };
}

export function runningOf(raw: unknown): Running | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const label = typeof r.label === "string" ? r.label.trim() : "";
  if (label === "") return null;
  return { label, since: typeof r.since === "string" ? r.since : "" };
}

function historyMessage(raw: unknown): HistoryMessage | null {
  if (!raw || typeof raw !== "object") return null;
  const m = raw as Record<string, unknown>;
  if (typeof m.id !== "number" || !Number.isInteger(m.id)) return null;
  const role = m.role === "person" || m.role === "joshua" ? m.role : "system";
  const message: HistoryMessage = {
    id: m.id,
    role,
    text: typeof m.text === "string" ? m.text : "",
    status: m.status === "failed" ? "failed" : "ok",
    at: typeof m.at === "string" ? m.at : "",
  };
  if (typeof m.turnId === "string") message.turnId = m.turnId;
  if (Array.isArray(m.tools)) message.tools = m.tools.filter((t): t is string => typeof t === "string");
  if (role === "person" && m.spoken === true) message.spoken = true;
  // The thread of a shared workspace names who wrote a person row.
  if (role === "person" && typeof m.who === "string" && m.who !== "") message.who = m.who;
  const files = fileRefs(m.attachments);
  if (files.length > 0) message.attachments = files;
  return message;
}

// Reads one page of the conversation from Joshua's transcript. Throws
// ApiError for a non-2xx answer and ConnectionLost when Joshua's backend
// cannot be reached. An abort through `signal` throws the AbortError unchanged.
export async function getHistory(
  person: string,
  opts: { limit?: number; before?: number; signal?: AbortSignal; workspace?: string } = {},
): Promise<HistoryPage> {
  const query = new URLSearchParams();
  if (opts.limit !== undefined) query.set("limit", String(opts.limit));
  if (opts.before !== undefined) query.set("before", String(opts.before));
  if (opts.workspace) query.set("workspace", opts.workspace);
  const qs = query.toString();
  let response: Response;
  try {
    response = await fetch(`${base(person)}/history${qs ? `?${qs}` : ""}`, {
      headers: { Accept: "application/json" },
      signal: opts.signal,
    });
  } catch (err) {
    if (isAbort(err)) throw err;
    throw new ConnectionLost("Joshua could not be reached");
  }
  if (!response.ok) throw await readError(response);
  let body: unknown;
  try {
    body = await response.json();
  } catch (err) {
    if (isAbort(err)) throw err;
    throw new ConnectionLost("the history answer was not readable");
  }
  const page = (body ?? {}) as {
    messages?: unknown;
    nextBefore?: unknown;
    pending?: unknown;
    running?: unknown;
  };
  const list = Array.isArray(page.messages) ? page.messages : [];
  return {
    messages: list.map(historyMessage).filter((m): m is HistoryMessage => m !== null),
    nextBefore:
      typeof page.nextBefore === "number" && Number.isInteger(page.nextBefore) ? page.nextBefore : null,
    pending: pendingOf(page.pending),
    running: runningOf(page.running),
  };
}

// The hold of one thread: the messages written while a turn still ran.

function heldList(raw: unknown, key: "held" | "dropped"): Held[] {
  const field = (raw as Record<string, unknown> | null)?.[key];
  const list: Held[] = [];
  for (const item of Array.isArray(field) ? field : []) {
    if (!item || typeof item !== "object") continue;
    const m = item as Record<string, unknown>;
    if (typeof m.id !== "string") continue;
    const files = fileRefs(m.attachments);
    list.push({
      id: m.id,
      text: typeof m.text === "string" ? m.text : "",
      at: typeof m.at === "string" ? m.at : "",
      ...(files.length > 0 ? { attachments: files } : {}),
    });
  }
  return list;
}

function holdState(raw: unknown): HoldState {
  return { held: heldList(raw, "held"), dropped: heldList(raw, "dropped") };
}

// The path of the hold routes. `workspace` names the thread as a query value,
// as it does for the history; a write sends it in the body instead.
function heldPath(person: string, path = "", workspace?: string): string {
  const query = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  return `/chat/${encodeURIComponent(person)}/held${path}${query}`;
}

/** The messages this thread holds, oldest first. */
export async function listHeld(person: string, workspace?: string): Promise<HoldState> {
  return holdState(await getJson<unknown>(heldPath(person, "", workspace)));
}

// A hold write that carries a file goes out with XMLHttpRequest, as a turn
// with a file does: only it says how much of the upload has gone out.
function postFormXhr(path: string, form: FormData, hooks: TurnHooks): Promise<unknown> {
  return new Promise<unknown>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}${path}`);
    xhr.setRequestHeader("Accept", "application/json");
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) hooks.onUploadProgress?.(e.loaded, e.total);
    };
    xhr.onerror = xhr.ontimeout = () => reject(new ConnectionLost("Joshua could not be reached"));
    xhr.onload = () => {
      let parsed: unknown;
      try {
        parsed = JSON.parse(xhr.responseText);
      } catch {
        // The body is not JSON: the status is all there is to say.
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        reject(apiErrorOf(xhr.status, parsed));
        return;
      }
      resolve(parsed);
    };
    xhr.send(form);
  });
}

/**
 * Holds one message, written while a turn of this thread runs. A message that
 * carries a file goes as multipart: the server lands the file where a turn's
 * file goes, and `hooks.onUploadProgress` hears how much of it has gone out.
 */
export async function addHeld(
  person: string,
  text: string,
  workspace?: string,
  file?: File | null,
  hooks: TurnHooks = {},
): Promise<HoldState> {
  if (!file) {
    return holdState(await postJson<unknown>(heldPath(person), { text, ...(workspace ? { workspace } : {}) }));
  }
  const form = new FormData();
  form.append("text", text);
  if (workspace) form.append("workspace", workspace);
  form.append("file", file);
  return holdState(await postFormXhr(heldPath(person), form, hooks));
}

/** Takes one held message back, before it goes. */
export async function dropHeld(person: string, id: string, workspace?: string): Promise<HoldState> {
  return holdState(await deleteJson<unknown>(heldPath(person, `/${encodeURIComponent(id)}`, workspace)));
}

/**
 * Empties the hold and gives its messages as the text of one turn: in order,
 * one per line. The server empties it in one step, so two screens never send
 * the same held message twice. `takeTicket` comes with a take that released a
 * file: the next turn sends it as `heldTake`, and it is good for one turn.
 */
export async function takeHeld(
  person: string,
  workspace?: string,
): Promise<HoldState & { text: string; takeTicket?: string }> {
  const body = await postJson<unknown>(heldPath(person, "/take"), workspace ? { workspace } : {});
  const { text, takeTicket } = (body ?? {}) as { text?: unknown; takeTicket?: unknown };
  return {
    text: typeof text === "string" ? text : "",
    ...(typeof takeTicket === "string" && takeTicket !== "" ? { takeTicket } : {}),
    ...holdState(body),
  };
}

// The draft of one composer: the text written and not sent. A draft waits for
// the person, where a held message waits for the turn.

function draftText(raw: unknown): string {
  const text = (raw as { text?: unknown } | null)?.text;
  return typeof text === "string" ? text : "";
}

function draftPath(person: string, workspace?: string): string {
  const query = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  return `/chat/${encodeURIComponent(person)}/draft${query}`;
}

/** The unsent text of this person's composer in this thread, or "". */
export async function readDraft(person: string, workspace?: string): Promise<string> {
  return draftText(await getJson<unknown>(draftPath(person, workspace)));
}

/** Keeps the unsent text of the composer. An empty text clears the draft. */
export async function saveDraft(person: string, text: string, workspace?: string): Promise<string> {
  return draftText(await postJson<unknown>(draftPath(person), { text, ...(workspace ? { workspace } : {}) }));
}

// What the viewer knows about one document, with none of its body. It comes
// from the viewer's own route `GET /documents/<owner>/<slug>.json`, a
// host-absolute path, behind the viewer's auth and the same owner checks as
// the document page. The answer is
// `no-store`, reads no body and runs no git command, so it is cheap to ask
// for again.
export interface DocumentMeta {
  title: string;
  kind: string;
  status: string;
  // When the document last changed. An open panel polls for a change of it.
  updated: string;
}

// Reads the title and the stamp of one document, or throws what went wrong:
// an `ApiError` with what the viewer said, a `TypeError` for a viewer that
// cannot be reached, and the `AbortError` of an abort. The document panel
// reads the document here and says the reason when the read fails
// (DocumentPanel.tsx).
export async function fetchDocumentMeta(url: string, signal?: AbortSignal): Promise<DocumentMeta> {
  const response = await fetch(`${url}.json`, { headers: { Accept: "application/json" }, signal });
  if (!response.ok) {
    throw await readError(response);
  }
  const body = (await response.json()) as Record<string, unknown> | null;
  if (!body || typeof body !== "object") {
    throw new ApiError(response.status, "the viewer sent no document");
  }
  const str = (key: string) => (typeof body[key] === "string" ? (body[key] as string) : "");
  return { title: str("title"), kind: str("kind"), status: str("status"), updated: str("updated") };
}

// Reads the title and the stamp of one document. `url` is the viewer's page
// for it (`Artifact.url`); the JSON is that path with `.json`. Any failure
// is null: a 404 for a document that is not this person's, an answer that is
// not readable, a viewer that cannot be reached, and an abort. The caller
// shows nothing then, so a card never carries an error of its own.
export async function getDocumentMeta(url: string, signal?: AbortSignal): Promise<DocumentMeta | null> {
  try {
    return await fetchDocumentMeta(url, signal);
  } catch {
    return null;
  }
}
