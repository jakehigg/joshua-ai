/**
 * The two controls beside the comments of a document: the checkbox "Joshua
 * edits live" and the button that sends the comments.
 *
 * The checkbox is the setting of the person on this document, and the server
 * keeps it, because the timer of the comments is on the server. It is on by
 * default: a comment then reaches Joshua two minutes after it was written,
 * and the button "Tell Joshua I am done" sends it now. The click posts
 * `<url>/comments/send`, and the viewer sends one event with every comment of
 * the person that no event holds yet.
 *
 * With the box off, the click of the checkbox posts `<url>/comments/live`:
 * the timer sends nothing, the comments stay open and unsent, the control
 * says how many are unsent, and the button reads "Send my comments to
 * Joshua". The box on again starts the timer for the comments that no event
 * holds.
 *
 * The control then shows the state of the turn, which it reads from the
 * comments of the person, so the person sees when the turn comes back:
 *
 * - `unsent`: a comment of theirs has no `sent_at`, and the button sends;
 * - `waiting`: an event holds their open comments and Joshua has not read
 *   them, so it is Joshua's turn;
 * - `reading`: Joshua read a comment of that event (`read_at`);
 * - `done`: Joshua resolved every comment an event held;
 * - `none`: they have no comment, and the button is disabled.
 *
 * While the turn is Joshua's, the control reads the document again every
 * `POLL_MS`, so the resolutions and the state arrive with no reload. With
 * `onPoll`, the page reads the whole document itself: the lines of a write of
 * Joshua then arrive with the comments, and the gutter moves each comment and
 * the open form onto the line that holds its text. A route that sends no
 * comment back in its answer, as the comments of an assignment do, reads the
 * page again the same way.
 */

import { useEffect, useState } from "react";

import { ApiError, getJson, postJson } from "../api/client";
import ErrorLine from "../ui/ErrorLine";
import type { DocComment } from "./CommentCard";

/** The answer of `POST <url>/comments/send`. */
interface SendAnswer {
  ok: boolean;
  /** How many comments the event held. */
  sent?: number;
  comments?: DocComment[];
}

/** The answer of `POST <url>/comments/live`. */
interface LiveAnswer {
  ok: boolean;
  /** The setting as the server kept it. */
  live: boolean;
  comments?: DocComment[];
}

/** How often the page asks again while the turn is Joshua's. */
export const POLL_MS = 5000;

/** What the checkbox reads. */
export const LIVE_LABEL = "Joshua edits live";

/** What the button reads with the box off. */
export const SEND_LABEL = "Send my comments to Joshua";

/** Where the comments of one person are on their way to Joshua and back. */
export type Turn = "none" | "unsent" | "waiting" | "reading" | "done";

/** What the control reads in each state, with the box on. */
export const LABELS: Record<Turn, string> = {
  none: "Tell Joshua I am done",
  unsent: "Tell Joshua I am done",
  waiting: "It is Joshua's turn",
  reading: "Joshua is reading",
  done: "Joshua is done",
};

/** The comments of `person` that no event holds and that are open. */
export function unsent(comments: DocComment[], person: string): number {
  return comments.filter(
    (comment) =>
      comment.author === person &&
      comment.resolved_at === null &&
      (comment.sent_at ?? null) === null,
  ).length;
}

/** The state of the turn of `person`, from the comments of the document. */
export function turnState(comments: DocComment[], person: string): Turn {
  const mine = comments.filter((comment) => comment.author === person);
  const sent = (comment: DocComment) => (comment.sent_at ?? null) !== null;
  if (mine.some((comment) => comment.resolved_at === null && !sent(comment))) {
    return "unsent";
  }
  const held = mine.filter(sent);
  if (held.length === 0) {
    return "none";
  }
  const open = held.filter((comment) => comment.resolved_at === null);
  if (open.length === 0) {
    return "done";
  }
  return open.some((comment) => (comment.read_at ?? null) !== null) ? "reading" : "waiting";
}

/** What the button reads: the state of the turn, and `live` the checkbox. */
export function label(turn: Turn, live: boolean): string {
  return !live && (turn === "unsent" || turn === "none") ? SEND_LABEL : LABELS[turn];
}

export default function TellJoshua({
  url,
  csrf,
  person,
  comments,
  live,
  onLive,
  onComments,
  onPoll,
}: {
  /** The route of the document: `/documents/<owner>/<slug>`. */
  url: string;
  /** The token of a write, or null when the page is read-only. */
  csrf: string | null;
  /** The person who signed in: the control sends their comments. */
  person: string;
  comments: DocComment[];
  /** "Joshua edits live" of this person on this document, from the server. */
  live: boolean;
  /** Keep the setting the server answered with. */
  onLive: (next: boolean) => void;
  onComments: (next: DocComment[]) => void;
  /** Read the whole document again, in place of the read of the comments. */
  onPoll?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const turn = turnState(comments, person);
  const joshuas = turn === "waiting" || turn === "reading";
  const open = unsent(comments, person);

  useEffect(() => {
    if (!joshuas) {
      return undefined;
    }
    const timer = setInterval(() => {
      if (onPoll !== undefined) {
        onPoll();
        return;
      }
      getJson<{ comments: DocComment[] }>(url)
        .then((answer) => {
          onComments(answer.comments);
        })
        .catch(() => {
          // The page keeps the comments it has; the next tick asks again.
        });
    }, POLL_MS);
    return () => {
      clearInterval(timer);
    };
  }, [joshuas, url, onComments, onPoll]);

  if (csrf === null || person === "") {
    return null;
  }

  /** Keep the comments of the answer, or read the page again when a route
   * sends none back. */
  function took(next: DocComment[] | undefined): void {
    if (next !== undefined) {
      onComments(next);
    } else if (onPoll !== undefined) {
      onPoll();
    }
  }

  async function send(): Promise<void> {
    setBusy(true);
    setError("");
    try {
      const answer = await postJson<SendAnswer>(`${url}/comments/send`, {
        csrf,
      });
      took(answer.comments);
    } catch (exc: unknown) {
      setError(exc instanceof ApiError ? exc.message : "the comments were not sent");
    } finally {
      setBusy(false);
    }
  }

  async function keepLive(next: boolean): Promise<void> {
    setBusy(true);
    setError("");
    try {
      const answer = await postJson<LiveAnswer>(`${url}/comments/live`, {
        csrf,
        live: next,
      });
      onLive(answer.live);
      took(answer.comments);
    } catch (exc: unknown) {
      setError(exc instanceof ApiError ? exc.message : "the setting was not saved");
    } finally {
      setBusy(false);
    }
  }

  return (
    <span className="d-tell">
      <label className="d-live">
        <input
          type="checkbox"
          checked={live}
          disabled={busy}
          onChange={(event) => {
            void keepLive(event.target.checked);
          }}
        />
        {LIVE_LABEL}
      </label>
      {!live && open > 0 && (
        <span className="d-unsent">{`${String(open)} unsent`}</span>
      )}
      <button
        className="j-btn sm d-tell-btn"
        type="button"
        disabled={busy || turn !== "unsent"}
        aria-busy={joshuas ? "true" : undefined}
        onClick={() => {
          void send();
        }}
      >
        {label(turn, live)}
      </button>
      {error !== "" && <ErrorLine text={error} />}
    </span>
  );
}
