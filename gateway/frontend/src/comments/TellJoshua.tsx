/**
 * "Tell Joshua I am done": the control beside the comments of a document.
 *
 * The click posts `<url>/comments/send`, and the viewer sends one event with
 * every comment of the person that no event holds yet. It is the main path: a
 * comment also reaches Joshua two minutes after it was written, and the click
 * sends it now.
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
 * the open form onto the line that holds its text.
 */

import { useEffect, useState } from "react";

import { ApiError, getJson, postJson } from "../api/client";
import ErrorLine from "../ui/ErrorLine";
import type { DocComment } from "./CommentCard";

/** The answer of `POST <url>/comments/send`. */
interface SendAnswer {
  ok: boolean;
  /** How many comments the event held. */
  sent: number;
  comments?: DocComment[];
}

/** How often the page asks again while the turn is Joshua's. */
export const POLL_MS = 5000;

/** Where the comments of one person are on their way to Joshua and back. */
export type Turn = "none" | "unsent" | "waiting" | "reading" | "done";

/** What the control reads in each state. */
export const LABELS: Record<Turn, string> = {
  none: "Tell Joshua I am done",
  unsent: "Tell Joshua I am done",
  waiting: "It is Joshua's turn",
  reading: "Joshua is reading",
  done: "Joshua is done",
};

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

export default function TellJoshua({
  url,
  csrf,
  person,
  comments,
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
  onComments: (next: DocComment[]) => void;
  /** Read the whole document again, in place of the read of the comments. */
  onPoll?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const turn = turnState(comments, person);
  const joshuas = turn === "waiting" || turn === "reading";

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

  async function send(): Promise<void> {
    setBusy(true);
    setError("");
    try {
      const answer = await postJson<SendAnswer>(`${url}/comments/send`, {
        csrf,
      });
      if (answer.comments !== undefined) {
        onComments(answer.comments);
      }
    } catch (exc: unknown) {
      setError(exc instanceof ApiError ? exc.message : "the comments were not sent");
    } finally {
      setBusy(false);
    }
  }

  return (
    <span className="d-tell">
      <button
        className="j-btn sm d-tell-btn"
        type="button"
        disabled={busy || turn !== "unsent"}
        aria-busy={joshuas ? "true" : undefined}
        onClick={() => {
          void send();
        }}
      >
        {LABELS[turn]}
      </button>
      {error !== "" && <ErrorLine text={error} />}
    </span>
  );
}
