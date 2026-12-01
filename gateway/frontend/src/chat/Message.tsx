// One message. The person's text is plain, in a bubble on the right. Joshua's
// text is Markdown, full width, with no bubble. A system row (a task prompt
// or an event) is one small, muted line at the left (EventLine, events.ts):
// an icon, the first sentence, a Question badge and its text for a question,
// and a chip for each link. It opens to the full text as Markdown, without the
// sentences that were written for Joshua, and Show raw gives the exact text. A failed
// transcript row shows its text in the error style. The time lines belong to
// the list (stamps.ts), not to a message.
//
// A Joshua answer can end with an `artifact` block, the path of a document
// the turn wrote. The block is never printed as code: the answer shows
// without it, and a card under the answer shows the document
// (ArtifactCard.tsx). An old answer can carry a `speech` block, which is
// taken out too and shows nowhere. Both blocks are part of the stored answer
// text, so a reloaded history row goes through this same code path.
// A person message that carried a photo or a PDF shows it above its bubble, at
// the right like the bubble, with no frame of its own (a file with no caption
// has no bubble at all): a photo as a thumbnail that opens the full image, a
// PDF, and every other file that is not a photo, as a chip with its name and
// its size and no `img` tag. A
// message that this screen just sent shows the file it holds; a message from
// the history shows the files the transcript row names, from the viewer's
// files route. A file the pipeline has not finished with has no address yet: a
// photo of it stands as a quiet box of the shape of a thumbnail, so the
// message keeps the place of the picture and no `img` tag asks for a file that
// cannot be served. The chat socket says when the file is ready to serve, and
// the box becomes the picture (useLive.ts, store.ts `applyReady`).
// A photo of the history stands in its own shape while it loads,
// and asks again a few times when it does not answer, so the broken-image
// glyph of the browser never shows: a photo that really fails ends as a chip
// that says so. The row of a message this screen sent carries the file it
// sent (`preview`, store.ts): the box holds those bytes until the served
// address answers and then swaps to it, so the picture never blinks out.
// A turn that waits for another turn of the conversation says so.
// A long job of a workspace that has not ended says so too (`Thinking`): one
// line at the bottom of the thread, with the words the workspace gave it and
// no time, which stays until the job ends (store.ts `View.running`).
// A message written while a turn runs (`Held`) is a person bubble that says
// it waits, with a button to take it back. A message that was not sent
// (`Dropped`) is the same bubble with its full text and a Send again button,
// so the words always come back to the person.
//
// In the thread of a shared workspace a person row carries `who`, the name of
// the person who wrote it. The thread then reads like a group messaging app:
// the signed-in person's own bubbles stay at the right (`mine`), every other
// person's bubble stands at the left, and each writer keeps one bubble colour
// of their own (`tone`). A small line above the bubble names them, once for a
// run of messages from the same person (`showWho`); the same line marks a run
// of Joshua's as Joshua. The list decides all three (MessageList.tsx). A
// personal thread gets none of them, so it keeps the layout it has: the
// person at the right, Joshua full width, and no name.

import { memo, useEffect, useMemo, useRef, useState } from "react";
import type { FileRef, Held } from "../api/client";
import { NO_CAPTION, type ChatMessage, type HeldMessage } from "./store";
import { fileSize } from "./fileSize";
import { useDocumentPanel } from "./DocumentPanel";
import { ARTIFACT_INFO, SPEECH_INFO, splitFence } from "./blocks";
import { ArtifactCard } from "./ArtifactCard";
import { Markdown } from "./Markdown";
import { cleanEvent, eventLinks, headline, isQuestion, questionPreview } from "./events";

// What a Joshua row is called above its answer, in a shared thread.
const JOSHUA = "Joshua";

export const ELAPSED_FROM_S = 5;
export const SLOW_FROM_S = 30;

export function Working({ since, waiting = false }: { since: string; waiting?: boolean }) {
  const start = new Date(since).getTime();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);
  const seconds = Number.isNaN(start) ? 0 : Math.max(0, Math.floor((now - start) / 1000));
  return (
    <div className="working" role="status">
      <span className="dots" aria-hidden="true">
        <span />
        <span />
        <span />
      </span>
      <span>
        {waiting
          ? "Waiting for Joshua to finish another turn…"
          : seconds >= SLOW_FROM_S
            ? "Joshua is still working, tools can take a while"
            : "Joshua is working…"}
      </span>
      {seconds >= ELAPSED_FROM_S && <span className="elapsed">{seconds} s</span>}
    </div>
  );
}

/**
 * The running charm of the thread: a long job of this workspace has started
 * and has not ended, so the person waits on Joshua.
 *
 * The line is the one the workspace gave it, which says what the person waits
 * on. It carries no kind of job and no elapsed time, and several jobs at once
 * are one line: core answers one charm for the workspace
 * (core/joshua_core/workspace_jobs.py). The end of the job takes the line
 * away, and there is no timeout.
 */
export function Thinking({ label }: { label: string }) {
  return (
    <div className="working" role="status">
      <span className="dots" aria-hidden="true">
        <span />
        <span />
        <span />
      </span>
      <span>{label}</span>
    </div>
  );
}

// A message written while a turn ran. It waits in the hold of the thread,
// on the server, and goes with every other waiting message as the next
// turn. Remove takes it back before it goes. A waiting message can carry a
// photo or a PDF: the row names the file, as a sent message does.
export function Held({
  message,
  onRemove,
}: {
  message: HeldMessage;
  onRemove: (id: string) => void;
}) {
  const names = message.attachments?.length
    ? message.attachments.map((file) => file.name)
    : message.fileName
      ? [message.fileName]
      : [];
  return (
    <article className="msg msg-person msg-held">
      {names.length > 0 && (
        <div className="msg-media">
          {names.map((name) => (
            <FileChip key={name} name={name} />
          ))}
        </div>
      )}
      {(names.length === 0 || message.text !== NO_CAPTION) && (
        <div className="bubble">{message.text}</div>
      )}
      <div className="held-note">
        <span>Waiting to go with the next turn</span>
        <button
          type="button"
          className="retry"
          onClick={() => onRemove(message.id)}
          aria-label={`Remove the waiting message: ${message.text}`}
        >
          Remove
        </button>
      </div>
    </article>
  );
}

// A message that was not sent, with its full text: one the hold gave up on,
// or one the server would not hold. Send again sends the same words as a new
// message, and Discard throws them away. A file of the message is named, and
// the person attaches it again if it still matters.
export function Dropped({
  message,
  onSend,
  onForget,
}: {
  message: Held;
  onSend: (id: string) => void;
  onForget: (id: string) => void;
}) {
  const names = message.attachments?.map((file) => file.name) ?? [];
  return (
    <article className="msg msg-person msg-dropped">
      {names.length > 0 && (
        <div className="msg-media">
          {names.map((name) => (
            <FileChip key={name} name={name} />
          ))}
        </div>
      )}
      <div className="bubble">{message.text}</div>
      <div className="held-note dropped-note">
        <span>Not sent: it waited too long</span>
        <button
          type="button"
          className="retry"
          onClick={() => onSend(message.id)}
          aria-label={`Send again: ${message.text}`}
        >
          Send again
        </button>
        <button
          type="button"
          className="retry"
          onClick={() => onForget(message.id)}
          aria-label={`Discard the message that was not sent: ${message.text}`}
        >
          Discard
        </button>
      </div>
    </article>
  );
}

// A file that is not a photo: its name and, when the message says how big it
// is, its size. The chat renders no `img` for it.
function FileChip({ name, url, size }: { name: string; url?: string; size?: number }) {
  const inner = (
    <>
      <span aria-hidden="true">📎</span>
      <span className="file-name">{name}</span>
      {size !== undefined && <span className="j-meta">{fileSize(size)}</span>}
    </>
  );
  return url ? (
    <a className="file-chip sent" href={url} target="_blank" rel="noopener noreferrer">
      {inner}
    </a>
  ) : (
    <span className="file-chip sent">{inner}</span>
  );
}

// How often a thumbnail asks again for a photo that did not answer, and how
// long it waits before each try. A photo that was just sent is stored a
// moment after the turn starts, so the first try can come too early.
export const THUMB_TRIES = 3;
export const THUMB_BACKOFF_MS = 600;

// A photo of the thread. The box keeps the shape of a thumbnail while the
// image loads, so the browser's broken-image glyph never shows. An `error` is
// tried again a few times, each after a longer wait; after that the photo is
// a chip that says it did not load.
//
// `fallback` is the same photo from the bytes the browser holds, for a message
// this screen just sent. It stands in the box, full size, until the served
// address answers, and then the box swaps to the served photo. A served photo
// that never answers leaves the local one on screen: it is the same picture,
// and the person is never shown a broken one.
function Thumb({ url, alt, fallback }: { url: string; alt: string; fallback?: string }) {
  const [shown, setShown] = useState(false);
  const [failed, setFailed] = useState(false);
  const [tries, setTries] = useState(0);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => {
    setShown(false);
    setFailed(false);
    setTries(0);
  }, [url]);
  useEffect(() => () => clearTimeout(timer.current), []);
  if (failed) {
    if (fallback) return <img className="thumb" src={fallback} alt={alt} />;
    return (
      <span className="file-chip sent thumb-failed" role="status">
        <span aria-hidden="true">🖼</span>
        <span className="file-name">{alt}</span>
        <span className="j-meta">did not load</span>
      </span>
    );
  }
  const again = () => {
    if (tries >= THUMB_TRIES) {
      setFailed(true);
      return;
    }
    const next = tries + 1;
    timer.current = setTimeout(() => setTries(next), THUMB_BACKOFF_MS * next);
  };
  const holding = !shown && !!fallback;
  return (
    <span className={`thumb-box${shown ? "" : holding ? " holding" : " waiting"}`}>
      {holding && <img className="thumb" src={fallback} alt={alt} />}
      <img
        className="thumb served"
        src={tries ? `${url}${url.includes("?") ? "&" : "?"}try=${tries}` : url}
        alt={holding ? "" : alt}
        loading="lazy"
        onLoad={() => setShown(true)}
        onError={again}
      />
    </span>
  );
}

// A photo the pipeline has not finished with: a quiet box of the shape a
// thumbnail takes, so the message keeps the place of its picture and no `img`
// tag asks for a file that cannot be served. The chat socket then says that
// the file is ready, and the box becomes the picture (store.ts `applyReady`).
function Waiting({ name }: { name: string }) {
  return (
    <span
      className="thumb-box waiting"
      role="status"
      aria-label={`${name} is still arriving`}
      title={name}
    />
  );
}

// A photo as a thumbnail. A tap shows it full size in the panel of the chat;
// outside a chat screen the link opens the image in a new tab. `preview` is
// the file this screen sent, when it sent this message: the thumbnail is
// those bytes until the served photo answers.
//
// A file the pipeline has not finished with has no address: a photo of it
// stands as the bytes this screen holds, or as a placeholder, and any other
// file as its chip.
function Attachment({ file, preview }: { file: FileRef; preview?: File }) {
  const panel = useDocumentPanel();
  const local = useObjectUrl(preview);
  if (file.mime.startsWith("image/") && !file.url) {
    if (local) return <img className="thumb" src={local} alt={file.name} />;
    if (file.ready === false) return <Waiting name={file.name} />;
  }
  if (file.mime.startsWith("image/") && file.url) {
    const url = file.url;
    return (
      <a
        className="thumb-link"
        href={url}
        target="_blank"
        rel="noopener noreferrer"
        onClick={(e) => {
          if (!panel.live) return;
          e.preventDefault();
          panel.open({ type: "image", image: { url, title: file.name } });
        }}
      >
        <Thumb url={url} alt={file.name} fallback={local ?? undefined} />
      </a>
    );
  }
  return <FileChip name={file.name} url={file.url} size={file.size} />;
}

// The address of the bytes a File holds, for as long as it is on screen, or
// null for a file that is not a photo. A photo of the composer and of a
// message this screen sent shows from these bytes, so it needs no server.
function useObjectUrl(file?: File | null): string | null {
  const url = useMemo(
    () =>
      file && file.type.startsWith("image/") && typeof URL.createObjectURL === "function"
        ? URL.createObjectURL(file)
        : null,
    [file],
  );
  useEffect(
    () => () => {
      if (url) URL.revokeObjectURL(url);
    },
    [url],
  );
  return url;
}

// The file this screen just sent. A photo shows from the bytes in memory, so
// it is on screen before any address of the server answers. Any other file is
// a chip with its name and its size.
function LocalFile({ file }: { file: File }) {
  const url = useObjectUrl(file);
  if (!url) return <FileChip name={file.name} size={file.size} />;
  return <img className="thumb" src={url} alt={file.name} />;
}

interface Props {
  message: ChatMessage;
  canRetry: boolean;
  onRetry: (message: ChatMessage) => void;
  /** Name the writer above the bubble: the first message of their run. */
  showWho?: boolean;
  /**
   * The signed-in person wrote it, so the bubble stands at the right. A row
   * of a personal thread, and a message this screen just sent, is theirs.
   */
  mine?: boolean;
  /** The colour class of the writer's bubble in a shared thread (tone.ts). */
  tone?: string;
}

function EventLine({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const [raw, setRaw] = useState(false);
  const question = isQuestion(text);
  const preview = question ? questionPreview(text) : "";
  const links = eventLinks(text);
  const cleaned = useMemo(() => cleanEvent(text), [text]);
  return (
    <div className="event-line">
      <div className="event-row">
        <button
          type="button"
          className="event-head"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
        >
          <span className="event-icon" aria-hidden="true">
            {question ? "❓" : "🔔"}
          </span>
          {question && <span className="event-badge">Question</span>}
          <span className="event-title">{headline(text) || "Event"}</span>
          {preview && <span className="event-preview">{preview}</span>}
        </button>
        {links.map((link) => (
          <a
            key={link.href}
            className="event-chip"
            href={link.href}
            target="_blank"
            rel="noopener noreferrer"
            title={link.href}
          >
            {link.label}
          </a>
        ))}
      </div>
      {open && (
        <div className="event-body">
          {raw ? <pre className="event-raw">{text}</pre> : <Markdown text={cleaned} />}
          <button type="button" className="event-raw-toggle" onClick={() => setRaw((r) => !r)}>
            {raw ? "Show formatted" : "Show raw"}
          </button>
        </div>
      )}
    </div>
  );
}

export const Message = memo(function Message({
  message,
  canRetry,
  onRetry,
  showWho,
  mine = true,
  tone = "",
}: Props) {
  const isPerson = message.role === "person";
  const pending = message.state === "pending";
  const answer = useMemo(() => {
    if (message.role !== "joshua") return null;
    const spoken = splitFence(message.text, SPEECH_INFO, pending);
    const artifact = splitFence(spoken.display, ARTIFACT_INFO, pending);
    return { display: artifact.display, artifact: artifact.content };
  }, [message.role, message.text, pending]);
  if (message.role === "system") {
    return (
      <article className="msg msg-system">
        <EventLine text={message.text} />
      </article>
    );
  }
  // A failed row from the transcript: its text is the error.
  const failedRow = message.serverId !== undefined && message.state === "failed";
  const hasFile = !!message.file || !!message.fileName || !!message.attachments?.length;
  const retryButton = !message.retried && (
    <button
      type="button"
      className="retry"
      onClick={() => onRetry(message)}
      disabled={!canRetry}
      aria-label="Retry: send the same text again"
    >
      Retry
    </button>
  );

  return (
    <article
      className={`msg ${isPerson ? (mine ? "msg-person" : "msg-person msg-other") : "msg-joshua"}`}
    >
      {isPerson ? (
        <>
          {showWho && message.who && <div className="msg-who">{message.who}</div>}
          {hasFile && (
            <div className="msg-media">
              {message.file ? (
                <LocalFile file={message.file} />
              ) : (
                message.fileName && <FileChip name={message.fileName} />
              )}
              {message.attachments?.map((file) => (
                <Attachment key={file.url ?? file.name} file={file} preview={message.preview} />
              ))}
            </div>
          )}
          {(!hasFile || message.text !== NO_CAPTION) && message.text && (
            <div className={`bubble${tone ? ` ${tone}` : ""}`}>{message.text}</div>
          )}
        </>
      ) : (
        <div className="reading">
          {showWho && <div className="msg-who">{JOSHUA}</div>}
          {failedRow ? (
            <div className="msg-error failed-row">{message.text}</div>
          ) : (
            <>
              {answer?.display && <Markdown text={answer.display} />}
              {answer?.artifact && <ArtifactCard content={answer.artifact} />}
            </>
          )}
          {pending && <Working since={message.ts} waiting={message.waiting} />}
        </div>
      )}
      {isPerson && message.refused && (
        <div className="msg-error" role="alert">
          <span>{message.refused}</span>
          {retryButton}
        </div>
      )}
      {!isPerson && !failedRow && (message.state === "failed" || message.state === "lost") && (
        <div className="msg-error" role="alert">
          <span>{message.error || "the connection was lost"}</span>
          {message.retryText && retryButton}
        </div>
      )}
    </article>
  );
});
