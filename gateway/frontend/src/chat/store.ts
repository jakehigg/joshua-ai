// The conversation as this screen shows it, in memory only.
//
// Joshua's transcript is the history. The browser stores none of it. A
// server row has `serverId`. A local message (no `serverId`) is one that
// this screen sent and that the transcript does not show yet: the person
// message of a turn and its Joshua answer while the answer streams, or a
// person message that the backend refused.
//
// A live message (`live`) is a row another screen wrote, which the chat socket
// pushed here (api/stream.ts): the message of another person of a shared
// workspace, and Joshua's answer as it arrives. It has no `serverId` either,
// because the socket sends no transcript id; the next history page brings the
// row with its id, and `reconcile` then drops the live one.

import type { FileRef, Held, HistoryMessage, HistoryPage, Pending, Running } from "../api/client";
import type { LiveEvent } from "../api/stream";
import { isSilentReply } from "./silent";

export type Role = "person" | "joshua" | "system";

// ok: complete. pending: the answer is arriving. failed: Joshua sent an
// error frame, or the transcript row is failed. lost: the connection broke
// before the end.
export type MessageState = "ok" | "pending" | "failed" | "lost";

export interface ChatMessage {
  id: string;
  // The transcript row id. Only server rows have it.
  serverId?: number;
  role: Role;
  text: string;
  // ISO time: when the message was sent, or when an answer started.
  ts: string;
  state: MessageState;
  // failed or lost: what went wrong, for the person.
  error?: string;
  // On a person message: the backend refused the turn (a non-2xx answer).
  refused?: string;
  // On a local Joshua message: the person text to send again on Retry.
  retryText?: string;
  // On a local Joshua message: the file to send again on Retry.
  retryFile?: File;
  // On a local Joshua message: the id of the person message it answers.
  forId?: string;
  // Retry was used; the button is not shown again.
  retried?: boolean;
  turnId?: string;
  tools?: string[];
  // On a person message: it was sent with Brief on (a spoken turn).
  spoken?: boolean;
  // On a person message of a shared workspace: the name of who wrote it.
  who?: string;
  // On a local person message: the name of the file sent with it, for the chip.
  fileName?: string;
  // On a local person message: the file itself, to send again on Retry.
  file?: File;
  // On a server person message: the files that came with it.
  attachments?: FileRef[];
  // On a server person message: the file this screen sent with it, kept so
  // the picture stays on screen until the served address answers.
  preview?: File;
  // On a local Joshua message: the turn waits for another turn of the
  // conversation to end.
  waiting?: boolean;
  // The row came over the chat socket: another screen wrote it, and the
  // transcript does not show it here yet.
  live?: boolean;
}

// One held message on screen: a message written while a turn ran, which the
// server holds for the next turn. `sending` is one the server has not
// answered for yet. `fileName` names the file of a message that is still
// going out, before the server's answer names it.
export interface HeldMessage extends Held {
  sending?: boolean;
  fileName?: string;
}

// The messages on screen and the cursor of the page before them. `running` is
// the running charm of a workspace thread: a long job of that workspace has
// not ended, and the list ends with the line of it until it does. The thread
// carries it, and the `status` event of the socket keeps it current
// (`applyStatus`).
export interface View {
  messages: ChatMessage[];
  nextBefore: number | null;
  pending: Pending | null;
  running: Running | null;
}

export const EMPTY_VIEW: View = {
  messages: [],
  nextBefore: null,
  pending: null,
  running: null,
};

// A reply that says nothing is not a message of the conversation (silent.ts).
function listed(rows: HistoryMessage[]): HistoryMessage[] {
  return rows.filter((m) => !(m.role === "joshua" && m.status !== "failed" && isSilentReply(m.text)));
}

export function serverKey(id: number): string {
  return `s${id}`;
}

export function fromServer(m: HistoryMessage): ChatMessage {
  return {
    id: serverKey(m.id),
    serverId: m.id,
    role: m.role,
    text: m.text,
    ts: m.at,
    state: m.status === "failed" ? "failed" : "ok",
    ...(m.turnId ? { turnId: m.turnId } : {}),
    ...(m.tools ? { tools: m.tools } : {}),
    ...(m.spoken ? { spoken: true } : {}),
    ...(m.who ? { who: m.who } : {}),
    ...(m.attachments ? { attachments: m.attachments } : {}),
  };
}

// The local messages a refresh keeps: an answer that is still pending, the
// person message it answers, and a refused person message that was not
// retried (the transcript never has it). A live row is not a local one:
// `keepLive` decides for it.
export function keepLocal(messages: ChatMessage[]): ChatMessage[] {
  const answering = new Set(
    messages
      .filter((m) => m.serverId === undefined && m.state === "pending" && m.forId)
      .map((m) => m.forId as string),
  );
  return messages.filter(
    (m) =>
      m.serverId === undefined &&
      !m.live &&
      (m.state === "pending" || answering.has(m.id) || (!!m.refused && !m.retried)),
  );
}

// The key of one row of a turn: a turn has one person row and one answer, so
// the pair says whether a page already holds what the socket pushed.
function turnKey(message: ChatMessage): string {
  return `${message.turnId ?? ""}:${message.role}`;
}

// The live rows a refresh keeps: the ones the page does not hold yet. A page
// that brings the row of a live one replaces it, with its transcript id.
export function keepLive(messages: ChatMessage[], fresh: ChatMessage[]): ChatMessage[] {
  const known = new Set(fresh.filter((m) => m.turnId).map(turnKey));
  return messages.filter((m) => m.live && !known.has(turnKey(m)));
}

function liveState(type: LiveEvent["type"]): MessageState {
  if (type === "delta") return "pending";
  return type === "error" ? "failed" : "ok";
}

// Puts the row of one socket event on screen (api/stream.ts).
//
// `message` adds the person's row, `delta` adds Joshua's answer and then grows
// it chunk by chunk, and `done` and `error` end it. A row of a turn this
// screen already shows — its own turn, or a row a history page brought — stays
// as it is, so no event shows a message twice.
export function applyLive(messages: ChatMessage[], event: LiveEvent): ChatMessage[] {
  const row = event.row;
  if (row === null || event.turnId === "") return messages;
  const role: Role = event.type === "message" ? row.role : "joshua";
  const found = messages.find((m) => m.turnId === event.turnId && m.role === role);
  if (found === undefined) {
    return [
      ...messages,
      {
        id: newId(),
        role,
        text: row.text,
        ts: row.at,
        state: liveState(event.type),
        live: true,
        turnId: event.turnId,
        ...(row.who ? { who: row.who } : {}),
        ...(row.tools ? { tools: row.tools } : {}),
        ...(row.error ? { error: row.error } : {}),
      },
    ];
  }
  if (!found.live) return messages;
  const patch: Partial<ChatMessage> = {
    text: event.type === "delta" ? found.text + row.text : row.text,
    state: liveState(event.type),
    ...(row.tools ? { tools: row.tools } : {}),
    ...(row.error ? { error: row.error } : {}),
  };
  return updateMessage(messages, found.id, patch);
}

// Puts the running charm of the thread on screen, as the socket says it.
//
// The `status` event carries the charm of the workspace, or null once the last
// long job of it has ended (api/stream.ts). An event of another kind, and an
// event with no `running` key, change nothing.
export function applyStatus(view: View, event: LiveEvent): View {
  if (event.type !== "status" || event.running === undefined) return view;
  return { ...view, running: event.running };
}

// Puts the address of one file on the message it belongs to.
//
// The `attachment` event of the socket says that a file of a message is filed
// and can be served (api/stream.ts). The message holds a placeholder for it
// until then, and the address turns that placeholder into the picture
// (Message.tsx). A message this screen does not hold, and a file the message
// does not name, change nothing: the next history page brings the row with its
// files.
export function applyReady(messages: ChatMessage[], event: LiveEvent): ChatMessage[] {
  const file = event.file;
  if (file === undefined) return messages;
  const found = messages.find((m) => m.serverId === file.messageId);
  if (found === undefined) return messages;
  const files = found.attachments;
  if (files === undefined || files[file.attachmentId] === undefined) return messages;
  const next = files.map((ref, index) =>
    index === file.attachmentId
      ? { ...ref, url: file.url, ready: true, ...(file.size !== undefined ? { size: file.size } : {}) }
      : ref,
  );
  return updateMessage(messages, found.id, { attachments: next });
}

/**
 * Whether the words of a saved draft reached a turn after all.
 *
 * A draft is a send the browser did not see arrive (draft.ts). The send may
 * have arrived all the same: the stream can end before the page sees the
 * `accepted` frame, and core then runs the turn to its end whoever is
 * connected. The thread says so in one of three ways: the newest message of
 * the person is those words, a message of the hold holds them, or the turn in
 * flight runs them. A send that no turn ever took matches none of the three.
 *
 * Only the newest message of the person counts, so the same words further up
 * the thread never answer for a send that was lost.
 */
export function reachedTurn(text: string, view: View, held: HeldMessage[]): boolean {
  const words = text.trim();
  if (!words) return false;
  if (held.some((m) => m.text.trim() === words)) return true;
  if (view.pending !== null && view.pending.text.trim() === words) return true;
  const last = view.messages.filter((m) => m.role === "person").at(-1);
  return last !== undefined && last.text.trim() === words;
}

// The text the backend gives a file that was sent with no caption of its own
// (shared/attachments.py). The row of the transcript carries it, so a local
// message with no text matches the row of itself by it.
export const NO_CAPTION = "(file attached — no caption)";

/**
 * The picture a sent message keeps while its stored file loads.
 *
 * A refresh puts the transcript row of a sent message on screen in place of
 * the local one. The row names the stored file, which the browser has to
 * fetch, so the picture the person is looking at would blink out. The file
 * this screen holds goes onto the row instead: the row shows those bytes
 * until the served address answers, and then swaps to it (Message.tsx).
 *
 * A row keeps the file it was given, so a later refresh does not lose it. A
 * local message that is still on screen keeps its own picture, and a row that
 * no local message matches shows the served file alone.
 */
function withPreviews(fresh: ChatMessage[], shown: ChatMessage[], kept: ChatMessage[]): ChatMessage[] {
  const before = new Map(
    shown.filter((m) => m.serverId !== undefined && m.preview).map((m) => [m.serverId, m.preview]),
  );
  const local = new Set(kept.map((m) => m.id));
  const sent = shown.filter(
    (m) => m.serverId === undefined && m.role === "person" && m.file && !local.has(m.id),
  );
  let next = 0;
  return fresh.map((row) => {
    const preview = before.get(row.serverId);
    if (preview) return { ...row, preview };
    const mine = sent[next];
    if (!mine || row.role !== "person" || !row.attachments?.length) return row;
    const caption = mine.text.trim();
    if (row.text !== caption && !(caption === "" && row.text === NO_CAPTION)) return row;
    next += 1;
    return { ...row, preview: mine.file };
  });
}

function unique(messages: ChatMessage[]): ChatMessage[] {
  const seen = new Set<number>();
  return messages.filter((m) => {
    if (m.serverId === undefined) return true;
    if (seen.has(m.serverId)) return false;
    seen.add(m.serverId);
    return true;
  });
}

// Puts the newest page on screen. The server list replaces the server rows.
// Older rows that "Load earlier" added stay when the new page joins them
// (an old row is at or after the oldest row of the new page); then the old
// cursor stays too. The live rows the page does not hold yet, and the local
// messages that `keepLocal` names, stay at the end.
export function reconcile(view: View, page: HistoryPage): View {
  const local = keepLocal(view.messages);
  const fresh = withPreviews(
    unique(listed(page.messages).map(fromServer)),
    view.messages,
    local,
  );
  const live = keepLive(view.messages, fresh);
  if (fresh.length === 0 || page.nextBefore === null) {
    return {
      messages: [...fresh, ...live, ...local],
      nextBefore: page.nextBefore,
      pending: page.pending,
      running: page.running,
    };
  }
  const oldest = Math.min(...fresh.map((m) => m.serverId as number));
  const shown = view.messages.filter((m) => m.serverId !== undefined);
  const joins = shown.some((m) => (m.serverId as number) >= oldest);
  const older = joins ? shown.filter((m) => (m.serverId as number) < oldest) : [];
  return {
    messages: [...older, ...fresh, ...live, ...local],
    nextBefore: older.length > 0 ? view.nextBefore : page.nextBefore,
    pending: page.pending,
    running: page.running,
  };
}

// Adds the page before the oldest row on screen. A row already on screen
// is not added again.
export function prependOlder(view: View, page: HistoryPage): View {
  const present = new Set(view.messages.map((m) => m.serverId).filter((id) => id !== undefined));
  const older = unique(listed(page.messages).map(fromServer)).filter(
    (m) => !present.has(m.serverId as number),
  );
  return {
    messages: [...older, ...view.messages],
    nextBefore: page.nextBefore,
    pending: view.pending,
    running: view.running,
  };
}

export function appendMessage(messages: ChatMessage[], ...added: ChatMessage[]): ChatMessage[] {
  return [...messages, ...added];
}

export function updateMessage(
  messages: ChatMessage[],
  id: string,
  patch: Partial<ChatMessage> | ((m: ChatMessage) => Partial<ChatMessage>),
): ChatMessage[] {
  return messages.map((m) =>
    m.id === id ? { ...m, ...(typeof patch === "function" ? patch(m) : patch) } : m,
  );
}

let counter = 0;

// A local message id. crypto.randomUUID needs a secure context, and this
// app can run on plain HTTP on a private network, so the id does not use it.
export function newId(): string {
  counter += 1;
  return `l${Date.now().toString(36)}-${counter.toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}
