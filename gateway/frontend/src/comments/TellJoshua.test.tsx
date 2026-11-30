import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { DocComment } from "./CommentCard";
import TellJoshua, { POLL_MS, turnState } from "./TellJoshua";

const COMMENT: DocComment = {
  id: "1",
  line_no: 3,
  line_text: "- Order the food",
  line_now: "- Order the food",
  stale: false,
  body: "Ask the baker first.",
  author: "alex",
  created_at: "2026-11-09T12:00:00+00:00",
  edited_at: null,
  resolved_at: null,
  resolution: null,
  sent_at: null,
  read_at: null,
};

const SENT = "2026-11-09T12:01:00+00:00";

function comment(fields: Partial<DocComment>): DocComment {
  return { ...COMMENT, ...fields };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/** The control, with the comments of the document and a record of the writes. */
function control(comments: DocComment[], csrf: string | null = "a-token") {
  const seen: DocComment[][] = [];
  const view = render(
    <TellJoshua
      url="/documents/alex/party"
      csrf={csrf}
      person="alex"
      comments={comments}
      onComments={(next) => seen.push(next)}
    />,
  );
  return { seen, view };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("the state of the turn", () => {
  it("is unsent while a comment of the person holds no sent_at", () => {
    expect(turnState([COMMENT], "alex")).toEqual("unsent");
    // A comment of somebody else is not the person's turn.
    expect(turnState([comment({ author: "mia" })], "alex")).toEqual("none");
    expect(turnState([], "alex")).toEqual("none");
  });

  it("is Joshua's turn once an event holds the comment, and reading once read", () => {
    expect(turnState([comment({ sent_at: SENT })], "alex")).toEqual("waiting");
    expect(turnState([comment({ sent_at: SENT, read_at: SENT })], "alex")).toEqual("reading");
  });

  it("is done when every comment an event held is resolved", () => {
    const done = comment({ sent_at: SENT, read_at: SENT, resolved_at: SENT, resolution: "done" });
    expect(turnState([done], "alex")).toEqual("done");
    // One comment still open keeps the turn Joshua's.
    expect(turnState([done, comment({ sent_at: SENT })], "alex")).toEqual("waiting");
  });

  it("asks again for a comment the person wrote after the event went", () => {
    expect(turnState([comment({ sent_at: SENT }), comment({ id: "2" })], "alex")).toEqual("unsent");
  });
});

describe("the control", () => {
  it("sends the unsent comments and takes the answer", async () => {
    const posted: { path: string; body: unknown }[] = [];
    vi.stubGlobal("fetch", (path: string, init: RequestInit) => {
      posted.push({ path, body: JSON.parse(String(init.body)) });
      return Promise.resolve(json({ ok: true, sent: 2, comments: [comment({ sent_at: SENT })] }));
    });
    const { seen } = control([COMMENT]);

    const button = screen.getByRole("button");
    expect(button.textContent).toEqual("Tell Joshua I am done");
    expect(button.hasAttribute("disabled")).toBe(false);
    fireEvent.click(button);

    await waitFor(() => {
      expect(seen.length).toEqual(1);
    });
    expect(posted).toEqual([
      {
        path: "/api/v1/documents/alex/party/comments/send",
        body: { csrf: "a-token" },
      },
    ]);
    expect(seen[0]?.[0]?.sent_at).toEqual(SENT);
  });

  it("says so when the event did not go", async () => {
    vi.stubGlobal("fetch", () =>
      Promise.resolve(json({ error: "Joshua is unreachable: the comments stay unsent." }, 503)),
    );
    control([COMMENT]);

    fireEvent.click(screen.getByRole("button"));

    expect(
      await screen.findByText("Joshua is unreachable: the comments stay unsent."),
    ).toBeDefined();
  });

  it("is disabled with nothing unsent, and reads the state of the turn", () => {
    const states: [DocComment[], string][] = [
      [[], "Tell Joshua I am done"],
      [[comment({ sent_at: SENT })], "It is Joshua's turn"],
      [[comment({ sent_at: SENT, read_at: SENT })], "Joshua is reading"],
      [[comment({ sent_at: SENT, resolved_at: SENT, resolution: "done" })], "Joshua is done"],
    ];
    for (const [comments, label] of states) {
      const { view } = control(comments);
      const button = screen.getByRole("button");
      expect(button.textContent).toEqual(label);
      expect(button.hasAttribute("disabled")).toBe(true);
      view.unmount();
    }
  });

  it("is not there on a page that cannot write", () => {
    control([COMMENT], null);

    expect(screen.queryByRole("button")).toBeNull();
  });

  it("reads the document again while the turn is Joshua's", async () => {
    vi.useFakeTimers();
    const asked: string[] = [];
    vi.stubGlobal("fetch", (path: string) => {
      asked.push(path);
      return Promise.resolve(json({ comments: [comment({ sent_at: SENT, read_at: SENT })] }));
    });
    const { seen } = control([comment({ sent_at: SENT })]);

    await vi.advanceTimersByTimeAsync(POLL_MS + 1);

    expect(asked).toEqual(["/api/v1/documents/alex/party"]);
    expect(seen[0]?.[0]?.read_at).toEqual(SENT);
  });

  it("reads nothing again once the turn is the person's", async () => {
    vi.useFakeTimers();
    const asked: string[] = [];
    vi.stubGlobal("fetch", (path: string) => {
      asked.push(path);
      return Promise.resolve(json({ comments: [] }));
    });
    control([COMMENT]);

    await vi.advanceTimersByTimeAsync(POLL_MS * 3);

    expect(asked).toEqual([]);
  });
});
