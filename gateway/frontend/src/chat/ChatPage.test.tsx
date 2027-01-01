import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SessionContext, type Session } from "../shell/Shell";
import { ChatPage } from "./ChatPage";
import * as draft from "./draft";
import { repliesWith, stubXhr } from "./fakeXhr";
import { FOCUS_REFRESH_MS, POLL_HIDDEN_MS, POLL_MS } from "./useHistory";

// The browser store of the unsent draft is a stand-in here.
vi.mock("./draft", () => ({
  saveDraft: vi.fn(async () => undefined),
  clearDraft: vi.fn(async () => undefined),
  loadDraft: vi.fn(async () => null),
}));

type Row = { id: number; role: string; text: string; status?: string; at?: string; turnId?: string };

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function rows(list: Row[]) {
  return list.map((r) => ({ status: "ok", at: "2026-01-01T10:00:00Z", ...r }));
}

// The reply core writes when a turn fails (FAILED_REPLY in core). A turn that
// a person left must never answer with it.
const FAILED_REPLY = "Sorry, something went wrong on my end. Please try again.";

// The document a card names, as the viewer's JSON route answers for it.
const DOC = { title: "Pumpkin soup", kind: "artifact", status: "draft", updated: "2026-02-01T10:00:00Z" };

// The hold of the thread, as the viewer's routes answer for it: list, add, and
// remove. `run` is core, which takes the oldest waiting message for a turn of
// its own.
function holdFake(initial: string[] = [], dropped: { id: string; text: string; at: string }[] = []) {
  let held = initial.map((text, i) => ({ id: `h${i + 1}`, text, at: "2026-01-01T10:00:00Z" }));
  let next = held.length;
  // What the hold gave up on. Every answer carries it with its full text, and
  // the server gives each dropped message once.
  const take = () => {
    const list = dropped;
    dropped = [];
    return list;
  };
  return {
    texts: () => held.map((m) => m.text),
    // Core drains the hold: the oldest waiting message goes to a turn.
    run: () => {
      held = held.slice(1);
    },
    handle(url: URL, init?: RequestInit) {
      if (init?.method === "DELETE") {
        const id = url.pathname.slice(url.pathname.lastIndexOf("/") + 1);
        held = held.filter((m) => m.id !== id);
      } else if (init?.method === "POST") {
        next += 1;
        const { text } = JSON.parse(String(init.body)) as { text: string };
        held = [...held, { id: `h${next}`, text, at: "2026-01-01T10:00:00Z" }];
      }
      return json({ held, dropped: take() });
    },
  };
}

// A fake backend. `history` answers each history call; `turn` holds the
// turn stream open until release(), then ends with `answer` as done.text.
// A `.json` path is the viewer's own route for a document, which a card
// reads its title from and the open panel polls. `held` is what the thread
// holds when the screen opens.
function backend(
  history: (url: URL) => Response | Promise<Response>,
  answer = "the answer",
  held: string[] = [],
  dropped: { id: string; text: string; at: string }[] = [],
) {
  const enc = new TextEncoder();
  let release: () => void = () => undefined;
  const hold = holdFake(held, dropped);
  const fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://test");
    if (url.pathname.endsWith("/history")) return history(url);
    if (url.pathname.includes("/held")) return hold.handle(url, init);
    if (url.pathname.endsWith(".json")) return json(DOC);
    if (init?.method === "POST") {
      const body = new ReadableStream<Uint8Array>({
        async start(controller) {
          controller.enqueue(enc.encode(`event: delta\ndata: ${JSON.stringify({ text: "work" })}\n\n`));
          await new Promise<void>((r) => (release = r));
          const done = { turn_id: "t-9", text: answer, tools: [] };
          controller.enqueue(enc.encode(`event: done\ndata: ${JSON.stringify(done)}\n\n`));
          controller.close();
        },
      });
      return new Response(body, { status: 200 });
    }
    return json({ error: "not found" }, 404);
  });
  vi.stubGlobal("fetch", fetch);
  const historyCalls = () =>
    fetch.mock.calls
      .map(([input]) => new URL(String(input), "http://test"))
      .filter((u) => u.pathname.endsWith("/history"));
  const turnBodies = () =>
    fetch.mock.calls
      .filter(([input]) => String(input).endsWith("/turns"))
      .map(([, init]) => JSON.parse(String(init?.body)) as { text: string });
  return { fetch, historyCalls, hold, turnBodies, release: () => release() };
}

function open(person = "alex", session: Session | null = null) {
  return render(
    <SessionContext.Provider value={session}>
      <MemoryRouter initialEntries={[`/chat/${person}`]}>
        <Routes>
          <Route path="/chat/:person" element={<ChatPage />} />
        </Routes>
      </MemoryRouter>
    </SessionContext.Provider>,
  );
}

// The session the app read, as the shell holds it for the screens under it.
// `max_file_bytes` is the upload limit of the instance, which the gateway
// sends from `channels.limits.max_attachment_bytes`.
function session(maxFileBytes: number): Session {
  return {
    person: { id: "alex", name: "Alex", role: "member" },
    anonymous: false,
    sections: [],
    chat_url: "/chat/alex",
    timezone: "America/New_York",
    max_file_bytes: maxFileBytes,
  };
}

function frame() {
  return document.querySelector(".doc-panel-frame") as HTMLIFrameElement | null;
}

// The visual viewport of a phone, which the software keyboard shrinks while
// the layout keeps its height (viewport.ts).
class FakeViewport extends EventTarget {
  height = window.innerHeight;
  offsetTop = 0;
  move(height: number, offsetTop = 0) {
    this.height = height;
    this.offsetTop = offsetTop;
    this.dispatchEvent(new Event("resize"));
  }
}

function fakeViewport(): FakeViewport {
  const vv = new FakeViewport();
  vi.stubGlobal("visualViewport", vv);
  return vv;
}

let now = 1_000_000;

describe("ChatPage history", () => {
  beforeEach(() => {
    now = 1_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("loads the newest page on mount and renders each role", async () => {
    const { historyCalls } = backend(() =>
      json({
        messages: rows([
          { id: 1, role: "person", text: "hello" },
          { id: 2, role: "joshua", text: "**hi** there" },
          { id: 3, role: "system", text: "Morning summary" },
          { id: 4, role: "joshua", text: "[error] no answer", status: "failed" },
        ]),
        nextBefore: null,
      }),
    );
    open();
    expect(screen.getByText("Loading…")).toBeTruthy();
    expect(await screen.findByText("hello")).toBeTruthy();
    expect(screen.getByText("hi").tagName).toBe("STRONG");
    const system = screen.getByText("Morning summary");
    expect(system.className).toBe("event-title");
    expect(screen.getByText("[error] no answer").className).toContain("msg-error");
    expect(screen.queryByText("Loading…")).toBeNull();
    expect(screen.queryByRole("button", { name: "Load earlier" })).toBeNull();
    expect(historyCalls()[0]?.search).toBe("?limit=50");
    expect(localStorage.getItem("joshua-chat:last-person")).toBe("alex");
    expect(Object.keys(localStorage).filter((k) => k.includes("history"))).toEqual([]);
  });

  it("shows a failed load inline with Retry, and sending still works", async () => {
    let fail = true;
    const { historyCalls, fetch, release } = backend(() =>
      fail
        ? json({ error: "Joshua is unreachable" }, 503)
        : json({ messages: rows([{ id: 1, role: "person", text: "back" }]), nextBefore: null }),
    );
    open();
    expect(await screen.findByText(/could not be loaded: Joshua is unreachable/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Message to Joshua"), { target: { value: "still here" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(fetch.mock.calls.some(([, init]) => init?.method === "POST")).toBe(true));
    await act(async () => release());
    fail = false;
    fireEvent.click(screen.getAllByRole("button", { name: "Retry" })[0] as HTMLElement);
    expect(await screen.findByText("back")).toBeTruthy();
    expect(historyCalls().length).toBeGreaterThanOrEqual(2);
  });

  it("refreshes on focus at most once per 10 s", async () => {
    const { historyCalls } = backend(() => json({ messages: [], nextBefore: null }));
    open();
    await waitFor(() => expect(historyCalls()).toHaveLength(1));
    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    expect(historyCalls()).toHaveLength(1);
    now += FOCUS_REFRESH_MS;
    act(() => {
      window.dispatchEvent(new Event("focus"));
      window.dispatchEvent(new Event("focus"));
    });
    await waitFor(() => expect(historyCalls()).toHaveLength(2));
    now += FOCUS_REFRESH_MS;
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await waitFor(() => expect(historyCalls()).toHaveLength(3));
  });

  it("does not refresh while a turn runs, and replaces the turn with the server rows after done", async () => {
    let serverRows: Row[] = [{ id: 1, role: "person", text: "earlier" }];
    const { historyCalls, release } = backend(() => json({ messages: rows(serverRows), nextBefore: null }));
    open();
    expect(await screen.findByText("earlier")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Message to Joshua"), { target: { value: "new question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("work")).toBeTruthy();
    now += FOCUS_REFRESH_MS * 3;
    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    expect(historyCalls()).toHaveLength(1);
    serverRows = [
      { id: 1, role: "person", text: "earlier" },
      { id: 2, role: "person", text: "new question", turnId: "t-9" },
      { id: 3, role: "joshua", text: "the server answer", turnId: "t-9" },
    ];
    await act(async () => release());
    expect(await screen.findByText("the server answer")).toBeTruthy();
    expect(historyCalls()).toHaveLength(2);
    expect(screen.getAllByText("new question")).toHaveLength(1);
    expect(screen.queryByText("the answer")).toBeNull();
  });

  it("loads the page before with nextBefore and prepends it", async () => {
    const { historyCalls } = backend((url) =>
      url.searchParams.get("before") === "5"
        ? json({ messages: rows([{ id: 3, role: "person", text: "oldest" }]), nextBefore: null })
        : json({ messages: rows([{ id: 5, role: "person", text: "newest" }]), nextBefore: 5 }),
    );
    open();
    expect(await screen.findByText("newest")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Load earlier" }));
    expect(await screen.findByText("oldest")).toBeTruthy();
    expect(historyCalls()[1]?.search).toBe("?limit=50&before=5");
    const texts = screen.getAllByText(/oldest|newest/).map((e) => e.textContent);
    expect(texts).toEqual(["oldest", "newest"]);
    expect(screen.queryByRole("button", { name: "Load earlier" })).toBeNull();
  });

  it("shows a failed Load earlier in a toast and keeps the list", async () => {
    backend((url) =>
      url.searchParams.get("before")
        ? json({ error: "Joshua is unreachable" }, 503)
        : json({ messages: rows([{ id: 5, role: "person", text: "newest" }]), nextBefore: 5 }),
    );
    open();
    expect(await screen.findByText("newest")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Load earlier" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Joshua is unreachable");
    expect(screen.getByText("newest")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Load earlier" }) as HTMLButtonElement).disabled).toBe(false);
  });
});

describe("ChatPage shell", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("sits in the viewer's navigation, with Chat current and every section a link", async () => {
    const session = {
      person: { id: "alex", name: "Alex", role: "member" },
      anonymous: false,
      sections: [
        { key: "wiki", label: "Wiki", path: "/wiki/" },
        { key: "documents", label: "Documents", path: "/documents" },
        { key: "chat", label: "Chat", path: "/chat/alex" },
      ],
      chat_url: "/chat/alex",
      timezone: "UTC",
    };
    const { fetch } = backend(() => json({ messages: rows([{ id: 1, role: "person", text: "hello" }]), nextBefore: null }));
    const plain = fetch.getMockImplementation();
    fetch.mockImplementation(async (input, init) => {
      const url = new URL(String(input), "http://test");
      if (url.pathname === "/api/v1/session") return json(session);
      return plain ? plain(input, init) : json({}, 404);
    });
    open();
    expect(await screen.findByText("hello")).toBeTruthy();
    const nav = (await screen.findAllByRole("navigation", { name: "Sections" }))[0] as HTMLElement;
    expect(nav.querySelector('[aria-current="page"]')?.textContent).toBe("Chat");
    expect(screen.getAllByRole("link", { name: "Wiki" })[0]?.getAttribute("href")).toBe("/wiki/");
    expect(screen.getAllByRole("link", { name: "Documents" })[0]?.getAttribute("href")).toBe("/documents");
    expect(screen.getAllByRole("link", { name: "Chat" })[0]?.getAttribute("href")).toBe("/chat/alex");
  });

  it("fits the shell to the visible viewport, so the keyboard never covers the composer", async () => {
    backend(() => json({ messages: [], nextBefore: null }));
    const vv = fakeViewport();
    const scroll = vi.spyOn(window, "scrollTo").mockImplementation(() => undefined);
    open();
    await screen.findByLabelText("Message to Joshua");
    const root = document.documentElement;
    expect(root.classList.contains("vv-fit")).toBe(true);
    // The keyboard opens: the shell takes the height of what shows.
    act(() => vv.move(400, 0));
    expect(root.style.getPropertyValue("--vvh")).toBe("400px");
    expect(root.classList.contains("kb-open")).toBe(true);
    // The input takes the focus: the page itself goes back to the top.
    act(() => screen.getByLabelText("Message to Joshua").focus());
    expect(scroll).toHaveBeenCalledWith(0, 0);
  });
});

describe("ChatPage document panel", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("shows the document of a card in a panel beside the conversation", async () => {
    const answer = "the recipe is ready\n\n```artifact\ndocuments/sam/pumpkin-soup.md\n```\n";
    backend(() => json({ messages: rows([{ id: 1, role: "joshua", text: answer }]), nextBefore: null }));
    open();
    const path = await screen.findByText("documents/sam/pumpkin-soup.md");
    const card = path.closest(".artifact-card") as HTMLElement;
    // The card carries the document's own title, from the viewer.
    expect(await screen.findByText("Pumpkin soup")).toBeTruthy();
    expect(card.querySelector(".artifact-path")?.textContent).toBe("documents/sam/pumpkin-soup.md");
    fireEvent.click(card.querySelector(".artifact-open") as HTMLButtonElement);
    // The viewer's own page, loaded by the frame.
    expect(frame()?.getAttribute("src")).toBe("/documents/sam/pumpkin-soup?embed=1");
    // The conversation is still there, under the panel.
    expect(screen.getByText("the recipe is ready")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Close the document" }));
    expect(document.querySelector(".doc-panel")).toBeNull();
    expect(screen.getByText("the recipe is ready")).toBeTruthy();
  });

  // The refine loop inside one turn: comment on lines in the panel, ask for
  // the comments to be applied, and the panel shows the new body at the end
  // of the same turn.
  it("reloads the open frame once when the answer writes that same document", async () => {
    const answer = "applied\n\n```artifact\ndocuments/sam/pumpkin-soup.md\n```\n";
    const { fetch, release } = backend(
      () => json({ messages: rows([{ id: 1, role: "joshua", text: answer }]), nextBefore: null }),
      answer,
    );
    open();
    const path = await screen.findByText("documents/sam/pumpkin-soup.md");
    fireEvent.click((path.closest(".artifact-card") as HTMLElement).querySelector(".artifact-open") as HTMLButtonElement);
    const before = frame();
    expect(before?.getAttribute("src")).toBe("/documents/sam/pumpkin-soup?embed=1");
    const list = screen.getByRole("log");
    fireEvent.change(screen.getByLabelText("Message to Joshua"), { target: { value: "apply my comments" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await act(async () => release());
    // A fresh query, on a new frame: no navigation the person can go back
    // through, and nothing cached.
    await waitFor(() => expect(frame()?.getAttribute("src")).toBe("/documents/sam/pumpkin-soup?embed=1&r=1"));
    expect(frame()).not.toBe(before);
    // The conversation was not remounted, so it keeps its scroll position.
    expect(screen.getByRole("log")).toBe(list);
    // The panel watches the document with the viewer's JSON route, and
    // takes the stamp of what the turn wrote as its baseline, so it does not
    // load this document a second time.
    const asked = fetch.mock.calls.filter(([u]) => String(u) === "/documents/sam/pumpkin-soup.json");
    expect(asked.length).toBeGreaterThan(0);
    await act(async () => new Promise((r) => setTimeout(r, 50)));
    expect(frame()?.getAttribute("src")).toBe("/documents/sam/pumpkin-soup?embed=1&r=1");
  });

  it("does not reload when the answer writes another document", async () => {
    const card = "here it is\n\n```artifact\ndocuments/sam/pumpkin-soup.md\n```\n";
    const answer = "a new one\n\n```artifact\ndocuments/sam/notes.md\n```\n";
    const { historyCalls, release } = backend(
      () => json({ messages: rows([{ id: 1, role: "joshua", text: card }]), nextBefore: null }),
      answer,
    );
    open();
    const path = await screen.findByText("documents/sam/pumpkin-soup.md");
    fireEvent.click((path.closest(".artifact-card") as HTMLElement).querySelector(".artifact-open") as HTMLButtonElement);
    const before = frame();
    fireEvent.change(screen.getByLabelText("Message to Joshua"), { target: { value: "write my notes" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await act(async () => release());
    // The turn has finished: it refreshed the history.
    await waitFor(() => expect(historyCalls()).toHaveLength(2));
    // The other document only changes the card; the panel keeps the
    // document it has open, on the frame it had.
    expect(frame()?.getAttribute("src")).toBe("/documents/sam/pumpkin-soup?embed=1");
    expect(frame()).toBe(before);
  });
});

describe("ChatPage workspace", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("passes the workspace to the history call and to the turn body", async () => {
    const { fetch, historyCalls, release } = backend(() => json({ messages: [], nextBefore: null }));
    render(
      <MemoryRouter initialEntries={["/chat/alex"]}>
        <Routes>
          <Route path="/chat/:person" element={<ChatPage workspace="notes" />} />
        </Routes>
      </MemoryRouter>,
    );
    await waitFor(() => expect(historyCalls()).toHaveLength(1));
    expect(historyCalls()[0]?.search).toBe("?limit=50&workspace=notes");
    fireEvent.change(screen.getByLabelText("Message to Joshua"), { target: { value: "hi" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await act(async () => release());
    const turn = fetch.mock.calls.find(([, init]) => init?.method === "POST");
    expect(String(turn?.[0])).toBe("/api/v1/chat/alex/turns");
    expect(JSON.parse(String(turn?.[1]?.body))).toEqual({ text: "hi", workspace: "notes" });
  });

  it("sends no workspace by default", async () => {
    const { fetch, historyCalls, release } = backend(() => json({ messages: [], nextBefore: null }));
    open();
    await waitFor(() => expect(historyCalls()).toHaveLength(1));
    expect(historyCalls()[0]?.search).toBe("?limit=50");
    fireEvent.change(screen.getByLabelText("Message to Joshua"), { target: { value: "hi" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await act(async () => release());
    const turn = fetch.mock.calls.find(([, init]) => init?.method === "POST");
    expect(JSON.parse(String(turn?.[1]?.body))).toEqual({ text: "hi" });
  });
});

describe("ChatPage person id", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("links back to the picker for an id that is not valid", () => {
    backend(() => json({ messages: [], nextBefore: null }));
    open("Not-Valid");
    expect(screen.getByText(/not a valid person id/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Choose another" }).getAttribute("href")).toBe("/chat");
  });
});

describe("ChatPage upload limit", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("refuses a file over the limit of the session, and names that limit", async () => {
    const { fetch } = backend(() => json({ messages: [], nextBefore: null }));
    open("alex", session(2 * 1024 * 1024));
    const input = (await screen.findByLabelText(
      "Attach a photo, a PDF, or a text file",
    )) as HTMLInputElement;
    const big = new File(["x"], "huge.png", { type: "image/png" });
    Object.defineProperty(big, "size", { value: 3 * 1024 * 1024 });
    Object.defineProperty(input, "files", { value: [big], configurable: true });
    fireEvent.change(input);
    expect(screen.getByRole("alert").textContent).toBe(
      "huge.png is too large; the limit is 2.0 MB",
    );
    // Nothing was attached, so no turn went out with it.
    expect(fetch.mock.calls.filter(([url]) => String(url).endsWith("/turns"))).toEqual([]);
  });
});

describe("ChatPage pending turn", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  // A turn that started now, so the line says "working" and not "still working".
  const SINCE = new Date().toISOString();
  const advance = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });

  it("shows that Joshua is working, polls every 3 s, and shows the reply when pending clears", async () => {
    let pending: unknown = { turnId: "t-1", state: "running", since: SINCE, text: "photo" };
    let list: Row[] = [{ id: 1, role: "person", text: "photo", turnId: "t-1" }];
    const { historyCalls } = backend(() => json({ messages: rows(list), nextBefore: null, pending }));
    open();
    await advance(0);
    expect(screen.getByText("Joshua is working…")).toBeTruthy();
    expect(historyCalls()).toHaveLength(1);
    await advance(POLL_MS);
    expect(historyCalls()).toHaveLength(2);
    await advance(POLL_MS);
    expect(historyCalls()).toHaveLength(3);

    pending = null;
    list = [...list, { id: 2, role: "joshua", text: "It works now", turnId: "t-1" }];
    await advance(POLL_MS);
    expect(screen.getByText("It works now")).toBeTruthy();
    expect(screen.queryByText("Joshua is working…")).toBeNull();
    // Nothing is pending, so the polling has stopped.
    const calls = historyCalls().length;
    await advance(POLL_MS * 5);
    expect(historyCalls()).toHaveLength(calls);
  });

  it("keeps the turn when the page is left, and shows the real answer on the way back", async () => {
    let pending: unknown = null;
    let list: Row[] = [];
    const { turnBodies } = backend(
      () => json({ messages: rows(list), nextBefore: null, pending }),
      "the real answer",
    );
    const page = open();
    await advance(0);
    fireEvent.change(screen.getByLabelText("Message to Joshua"), { target: { value: "rotate it" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await advance(0);
    expect(screen.getByText("rotate it")).toBeTruthy();

    // He left the workspace while the turn ran: the page goes, and with it the
    // stream. Core keeps the turn, so the history still names it as pending.
    pending = { turnId: "t-9", state: "running", since: SINCE, text: "rotate it" };
    list = [{ id: 1, role: "person", text: "rotate it", turnId: "t-9" }];
    page.unmount();
    await advance(0);

    open(); // and he came back
    await advance(0);
    expect(screen.getByText("Joshua is working…")).toBeTruthy();
    expect(screen.queryByText(FAILED_REPLY)).toBeNull();

    // The turn ended while he was away. The answer comes from the history.
    pending = null;
    list = [...list, { id: 2, role: "joshua", text: "the real answer", turnId: "t-9" }];
    await advance(POLL_MS);
    expect(screen.getByText("the real answer")).toBeTruthy();
    expect(screen.queryByText("Joshua is working…")).toBeNull();
    expect(screen.queryByText(FAILED_REPLY)).toBeNull();
    expect(screen.queryByText("the connection was lost")).toBeNull();
    // One turn went out: coming back never sends the message again.
    expect(turnBodies()).toHaveLength(1);
  });

  it("says that a queued turn waits, and shows its message before the transcript has it", async () => {
    backend(() =>
      json({
        messages: rows([{ id: 1, role: "joshua", text: "earlier answer" }]),
        nextBefore: null,
        pending: { turnId: "t-2", state: "queued", since: SINCE, text: "the photo caption" },
      }),
    );
    open();
    await advance(0);
    expect(screen.getByText("Waiting for Joshua to finish another turn…")).toBeTruthy();
    expect(screen.getByText("the photo caption")).toBeTruthy();
  });

  it("does not show the message twice once the transcript holds it", async () => {
    backend(() =>
      json({
        messages: rows([{ id: 1, role: "person", text: "the photo caption", turnId: "t-2" }]),
        nextBefore: null,
        pending: { turnId: "t-2", state: "running", since: SINCE, text: "the photo caption" },
      }),
    );
    open();
    await advance(0);
    expect(screen.getAllByText("the photo caption")).toHaveLength(1);
  });

  it("polls slowly while the tab is hidden, and refreshes at once when it shows again", async () => {
    const { historyCalls } = backend(() =>
      json({ messages: [], nextBefore: null, pending: { turnId: "t-1", state: "running", since: SINCE, text: "" } }),
    );
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    open();
    await advance(0);
    expect(historyCalls()).toHaveLength(1);
    await advance(POLL_MS * 3);
    expect(historyCalls()).toHaveLength(1);
    await advance(POLL_HIDDEN_MS);
    expect(historyCalls()).toHaveLength(2);
    visibility.mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await advance(0);
    expect(historyCalls()).toHaveLength(3);
  });

  it("does not poll when nothing is pending", async () => {
    const { historyCalls } = backend(() => json({ messages: [], nextBefore: null, pending: null }));
    open();
    await advance(0);
    await advance(POLL_MS * 4);
    expect(historyCalls()).toHaveLength(1);
  });

  it("shows the thumbnail of a photo in the history, and a chip for a PDF", async () => {
    backend(() =>
      json({
        messages: rows([
          {
            id: 1,
            role: "person",
            text: "look",
            attachments: [
              { name: "IMG_1.jpg", mime: "image/jpeg", url: "/api/v1/files/wiki/attachments/2026/11/a.jpg" },
              { name: "bill.pdf", mime: "application/pdf", url: "/api/v1/files/attachments/2026/11/b.pdf" },
            ],
          } as Row,
        ]),
        nextBefore: null,
        pending: null,
      }),
    );
    open();
    await advance(0);
    const img = screen.getByAltText("IMG_1.jpg") as HTMLImageElement;
    expect(img.getAttribute("src")).toBe("/api/v1/files/wiki/attachments/2026/11/a.jpg");
    expect(img.closest("a")?.getAttribute("href")).toBe("/api/v1/files/wiki/attachments/2026/11/a.jpg");
    const chip = screen.getByText("bill.pdf").closest("a");
    expect(chip?.getAttribute("href")).toBe("/api/v1/files/attachments/2026/11/b.pdf");
  });

  it("offers to send again a draft that did not arrive, with its file, and then sends it", async () => {
    const file = new File(["pixels"], "photo.png", { type: "image/png" });
    vi.mocked(draft.loadDraft).mockResolvedValueOnce({
      person: "alex",
      workspace: "",
      text: "the rotation",
      file,
      savedAt: 1,
    });
    backend(() => json({ messages: [], nextBefore: null, pending: null }));
    const sent = stubXhr(repliesWith(['event: done\ndata: {"turn_id":"t","text":"ok","tools":[]}\n\n']));
    open();
    await advance(0);
    expect(screen.getByText(/Your photo didn't finish uploading \(photo\.png\)/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await advance(10);
    expect(sent).toHaveLength(1);
    expect(((sent[0]?.body as FormData).get("file") as File).name).toBe("photo.png");
    expect((sent[0]?.body as FormData).get("text")).toBe("the rotation");
    expect(screen.queryByText(/didn't finish uploading/)).toBeNull();
  });

  // The stream of a send can end before the page sees the `accepted` frame,
  // and core runs the turn to its end all the same. The words are then in the
  // thread, so the draft of that send is no failed send.
  it("drops a draft whose words reached a turn, and shows no banner", async () => {
    vi.mocked(draft.loadDraft).mockResolvedValueOnce({
      person: "alex",
      workspace: "",
      text: "merge it",
      file: null,
      savedAt: 1,
    });
    backend(() =>
      json({
        messages: rows([
          { id: 1, role: "person", text: "merge it" },
          { id: 2, role: "joshua", text: "Merged, and the branch is gone." },
        ]),
        nextBefore: null,
        pending: null,
      }),
    );
    open();
    await advance(0);
    expect(screen.getByText("Merged, and the branch is gone.")).toBeTruthy();
    expect(screen.queryByText(/didn't finish sending/)).toBeNull();
    expect(draft.clearDraft).toHaveBeenCalledWith("alex", "");
  });

  // The hold has the words: core takes them for a turn of its own, so the send
  // arrived and the banner would offer to send them a second time.
  it("drops a draft whose words wait in the hold", async () => {
    vi.mocked(draft.loadDraft).mockResolvedValueOnce({
      person: "alex",
      workspace: "",
      text: "merge it",
      file: null,
      savedAt: 1,
    });
    backend(
      () =>
        json({
          messages: [],
          nextBefore: null,
          pending: { turnId: "t-1", state: "running", since: SINCE, text: "look again" },
        }),
      "the answer",
      ["merge it"],
    );
    open();
    await advance(0);
    expect(screen.getByText("Waiting to go as the next turn")).toBeTruthy();
    expect(screen.queryByText(/didn't finish sending/)).toBeNull();
    expect(draft.clearDraft).toHaveBeenCalledWith("alex", "");
  });

  // A send that really did not arrive still offers its words: the thread shows
  // them nowhere.
  it("keeps the banner when the thread shows the words of no turn", async () => {
    vi.mocked(draft.loadDraft).mockResolvedValueOnce({
      person: "alex",
      workspace: "",
      text: "merge it",
      file: null,
      savedAt: 1,
    });
    backend(() =>
      json({
        messages: rows([
          { id: 1, role: "person", text: "look at the diff" },
          { id: 2, role: "joshua", text: "It reads well." },
        ]),
        nextBefore: null,
        pending: null,
      }),
    );
    open();
    await advance(0);
    expect(screen.getByText("Your last message didn't finish sending.")).toBeTruthy();
    expect(draft.clearDraft).not.toHaveBeenCalled();
  });

  it("drops a draft on Discard", async () => {
    vi.mocked(draft.loadDraft).mockResolvedValueOnce({
      person: "alex",
      workspace: "",
      text: "lost words",
      file: null,
      savedAt: 1,
    });
    backend(() => json({ messages: [], nextBefore: null, pending: null }));
    open();
    await advance(0);
    expect(screen.getByText("Your last message didn't finish sending.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(draft.clearDraft).toHaveBeenCalledWith("alex", "");
    expect(screen.queryByText(/didn't finish sending/)).toBeNull();
  });

  it("shows the upload toast while a photo goes out, and nothing after the ack", async () => {
    backend(() => json({ messages: [], nextBefore: null, pending: null }));
    const sent = stubXhr();
    open();
    await advance(0);
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File(["pixels"], "photo.png", { type: "image/png" })] } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(screen.getByText("Uploading photo… 0%")).toBeTruthy();
    act(() => sent[0]?.uploaded(42, 100));
    expect(screen.getByText("Uploading photo… 42%")).toBeTruthy();
    act(() => sent[0]?.uploaded(100, 100));
    expect(screen.getByText("Saving your photo…")).toBeTruthy();
    act(() => sent[0]?.chunk('event: accepted\ndata: {"turn_id":"t-3"}\n\n'));
    // The toast is only for the upload: nothing covers the conversation while
    // the turn runs.
    expect(document.querySelector(".toast-progress")).toBeNull();
    act(() => sent[0]?.chunk('event: delta\ndata: {"text":"Nice"}\n\n'));
    expect(document.querySelector(".toast-progress")).toBeNull();
    expect(screen.getByText("Nice")).toBeTruthy();
    await act(async () => {
      sent[0]?.answer(200, 'event: done\ndata: {"turn_id":"t-3","text":"Nice","tools":[]}\n\n');
    });
  });

  it("finds the reply of a stream that broke after the ack", async () => {
    let list: Row[] = [];
    let pending: unknown = null;
    backend(() => json({ messages: rows(list), nextBefore: null, pending }));
    const sent = stubXhr();
    open();
    await advance(0);
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File(["pixels"], "photo.png", { type: "image/png" })] } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    act(() => sent[0]?.chunk('event: accepted\ndata: {"turn_id":"t-3"}\n\n'));
    // The phone locked: the connection closes with no answer.
    list = [{ id: 1, role: "person", text: "(file attached — no caption)", turnId: "t-3" }];
    pending = { turnId: "t-3", state: "running", since: SINCE, text: "" };
    await act(async () => {
      sent[0]?.fail();
    });
    await advance(POLL_MS);
    expect(screen.getByText("Joshua is working…")).toBeTruthy();
    expect(screen.queryByText("the connection was lost")).toBeNull();
    // The turn ended on the server.
    pending = null;
    list = [...list, { id: 2, role: "joshua", text: "Landscape now", turnId: "t-3" }];
    await advance(POLL_MS);
    expect(screen.getByText("Landscape now")).toBeTruthy();
    expect(screen.queryByText("Joshua is working…")).toBeNull();
  });
});

describe("ChatPage when the page comes back", () => {
  let now = 5_000_000;
  beforeEach(() => {
    now = 5_000_000;
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
    vi.spyOn(Date, "now").mockImplementation(() => now);
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });
  const advance = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  const SINCE = new Date().toISOString();
  const RUNNING = { turnId: "t-1", state: "running", since: SINCE, text: "" };

  // Each way a page can come back: the history is fetched again, and the
  // working line shows, and the polling starts.
  it.each([
    ["visibilitychange", () => document.dispatchEvent(new Event("visibilitychange"))],
    ["pageshow", () => window.dispatchEvent(new Event("pageshow"))],
    ["online", () => window.dispatchEvent(new Event("online"))],
    ["focus", () => window.dispatchEvent(new Event("focus"))],
  ])("shows the working line when the page is back (%s)", async (_name, resume) => {
    let pending: unknown = null;
    const { historyCalls } = backend(() =>
      json({ messages: rows([{ id: 1, role: "person", text: "photo", turnId: "t-1" }]), nextBefore: null, pending }),
    );
    open();
    await advance(0);
    expect(screen.queryByText("Joshua is working…")).toBeNull();
    // The phone was away: the turn went on without this page.
    pending = RUNNING;
    now += FOCUS_REFRESH_MS + 1;
    act(() => resume());
    await advance(0);
    expect(screen.getByText("Joshua is working…")).toBeTruthy();
    const calls = historyCalls().length;
    await advance(POLL_MS);
    expect(historyCalls().length).toBeGreaterThan(calls);
  });

  // A stream that the phone killed: no error comes, and no byte.
  function deadStream() {
    const enc = new TextEncoder();
    let history: () => Response = () => json({ messages: [], nextBefore: null, pending: null });
    const fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), "http://test");
      if (url.pathname.endsWith("/history")) return history();
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(enc.encode('event: accepted\ndata: {"turn_id":"t-1"}\n\n'));
          init?.signal?.addEventListener("abort", () =>
            controller.error(Object.assign(new Error("aborted"), { name: "AbortError" })),
          );
        },
      });
      return new Response(body, { status: 200 });
    });
    vi.stubGlobal("fetch", fetch);
    return { setHistory: (h: () => Response) => (history = h) };
  }

  it("drops a stream that went quiet when the page is back, and shows the pending turn", async () => {
    const { setHistory } = deadStream();
    open();
    await advance(0);
    fireEvent.change(screen.getByLabelText("Message to Joshua"), { target: { value: "rotate it" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await advance(0);
    // The local message and its working line are on screen.
    expect(screen.getAllByText("rotate it")).toHaveLength(1);

    setHistory(() =>
      json({
        messages: rows([{ id: 5, role: "person", text: "rotate it", turnId: "t-1" }]),
        nextBefore: null,
        pending: RUNNING,
      }),
    );
    now += 60_000; // the phone slept for a minute, with no byte
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    await advance(0);
    await advance(10);
    expect(screen.getByText("Joshua is working…")).toBeTruthy();
    expect(screen.getAllByText("rotate it")).toHaveLength(1);
    expect(screen.queryByText("the connection was lost")).toBeNull();
  });

  it("keeps a stream that is quiet for a short time", async () => {
    deadStream();
    open();
    await advance(0);
    fireEvent.change(screen.getByLabelText("Message to Joshua"), { target: { value: "hi" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await advance(0);
    now += 10_000;
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    await advance(10);
    // Still streaming: the composer is busy.
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("ChatPage held messages", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  const SINCE = new Date().toISOString();
  const advance = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  const WAITING = "Waiting to go as the next turn";

  function write(text: string) {
    fireEvent.change(screen.getByLabelText("Message to Joshua"), { target: { value: text } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
  }

  it("sends a message at once when no turn runs", async () => {
    const { hold, turnBodies } = backend(() => json({ messages: [], nextBefore: null, pending: null }));
    open();
    await advance(0);
    write("the first thing");
    await advance(0);
    // Nothing waits for anything: the message is the turn, and the hold of the
    // thread stays empty.
    expect(turnBodies()).toEqual([{ text: "the first thing" }]);
    expect(screen.queryByText(WAITING)).toBeNull();
    expect(hold.texts()).toEqual([]);
  });

  it("sends a message at once after a turn Joshua started on his own ended", async () => {
    // A background event — a developer task that ended — gave Joshua a turn of
    // this thread, which the history names as pending while it runs.
    let pending: unknown = { turnId: "t-1", state: "running", since: SINCE, text: "" };
    const { hold, turnBodies } = backend(() => json({ messages: [], nextBefore: null, pending }));
    open();
    await advance(0);
    pending = null;
    await advance(POLL_MS);
    write("and now this");
    await advance(0);
    // That turn has ended, so the message starts a turn and does not wait.
    expect(turnBodies()).toEqual([{ text: "and now this" }]);
    expect(screen.queryByText(WAITING)).toBeNull();
    expect(hold.texts()).toEqual([]);
  });

  it("sends a message at once while the charm of a long job is on", async () => {
    // The workspace said `job_started` and no `job_ended` yet: the charm stands
    // in the thread, and it is not a turn.
    const { hold, turnBodies } = backend(() =>
      json({
        messages: [],
        nextBefore: null,
        pending: null,
        running: { label: "still working", since: SINCE },
      }),
    );
    open();
    await advance(0);
    expect(screen.getByText("still working")).toBeTruthy();
    write("how is it going");
    await advance(0);
    // The charm never holds a message: the send starts a turn.
    expect(turnBodies()).toEqual([{ text: "how is it going" }]);
    expect(screen.queryByText(WAITING)).toBeNull();
    expect(hold.texts()).toEqual([]);
  });

  it("takes each message written while a turn runs, and leaves them to core", async () => {
    let pending: unknown = null;
    const { hold, turnBodies, release } = backend(() => json({ messages: [], nextBefore: null, pending }));
    open();
    await advance(0);
    write("first");
    await advance(0);
    expect(screen.getByText("work")).toBeTruthy();
    write("second");
    await advance(0);
    write("third");
    await advance(0);
    // Both are on screen, marked as waiting, and no second turn went out.
    expect(screen.getAllByText(WAITING)).toHaveLength(2);
    expect(screen.getByText("second")).toBeTruthy();
    expect(hold.texts()).toEqual(["second", "third"]);
    expect(turnBodies()).toHaveLength(1);

    await act(async () => release());
    await advance(0);
    // The turn is over, and the screen sends nothing: core takes the oldest
    // waiting message for a turn of its own, which the history shows as
    // pending, and the row leaves the waiting list.
    expect(turnBodies()).toEqual([{ text: "first" }]);
    expect(hold.texts()).toEqual(["second", "third"]);
    hold.run();
    pending = { turnId: "t-2", state: "running", since: SINCE, text: "second" };
    await advance(POLL_MS);
    expect(screen.getAllByText(WAITING)).toHaveLength(1);
    expect(hold.texts()).toEqual(["third"]);
    expect(turnBodies()).toHaveLength(1);
  });

  it("takes a waiting message back before it goes", async () => {
    const { hold, turnBodies, release } = backend(() => json({ messages: [], nextBefore: null, pending: null }));
    open();
    await advance(0);
    write("first");
    await advance(0);
    write("second");
    await advance(0);
    fireEvent.click(screen.getByRole("button", { name: "Remove the waiting message: second" }));
    await advance(0);
    expect(screen.queryByText(WAITING)).toBeNull();
    expect(screen.queryByText("second")).toBeNull();
    expect(hold.texts()).toEqual([]);

    await act(async () => release());
    await advance(0);
    expect(turnBodies()).toEqual([{ text: "first" }]);
  });

  it("holds a message that carries a file, names the file, and takes it back", async () => {
    const empty = () => json({ messages: [], nextBefore: null, pending: null });
    const { hold, turnBodies, release } = backend(empty);
    const sent = stubXhr();
    open();
    await advance(0);
    write("first");
    await advance(0);
    // The paperclip stays live while the turn runs.
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    expect(input.disabled).toBe(false);
    fireEvent.change(input, {
      target: { files: [new File(["pixels"], "photo.png", { type: "image/png" })] },
    });
    write("look at this");
    await advance(0);
    // The waiting row names the file, and no second turn went out.
    expect(screen.getByText(WAITING)).toBeTruthy();
    expect(screen.getByText("photo.png")).toBeTruthy();
    expect(turnBodies()).toHaveLength(1);
    expect(sent[0]?.url).toBe("/api/v1/chat/alex/held");
    const form = sent[0]?.body as FormData;
    expect(form.get("text")).toBe("look at this");
    expect((form.get("file") as File).name).toBe("photo.png");

    const row = {
      id: "h1",
      text: "look at this",
      at: "2026-01-01T10:00:00Z",
      attachments: [{ name: "photo.png", mime: "image/png" }],
    };
    await act(async () => {
      sent[0]?.uploaded(1, 1);
      sent[0]?.answer(200, JSON.stringify({ held: [row], dropped: [] }));
    });
    await advance(0);
    expect(screen.getByText("photo.png")).toBeTruthy();

    // The waiting message goes back before it is sent.
    fireEvent.click(screen.getByRole("button", { name: "Remove the waiting message: look at this" }));
    await advance(0);
    expect(screen.queryByText(WAITING)).toBeNull();
    expect(screen.queryByText("photo.png")).toBeNull();
    await act(async () => release());
    await advance(0);
    expect(turnBodies()).toEqual([{ text: "first" }]);
    expect(hold.texts()).toEqual([]);
  });

  it("shows what the thread holds when the page opens, and sends none of it", async () => {
    let pending: unknown = { turnId: "t-1", state: "running", since: SINCE, text: "first" };
    const { turnBodies, hold } = backend(
      () => json({ messages: [], nextBefore: null, pending }),
      "the answer",
      ["second", "third"],
    );
    open();
    await advance(0);
    // The page is new, and the hold is the server's: both messages are there.
    expect(screen.getAllByText(WAITING)).toHaveLength(2);
    expect(screen.getByText("third")).toBeTruthy();
    expect(turnBodies()).toHaveLength(0);

    // A message written now joins them, and the page sends none of them.
    write("fourth");
    await advance(0);
    expect(hold.texts()).toEqual(["second", "third", "fourth"]);
    expect(turnBodies()).toHaveLength(0);

    // Core empties the hold, one turn at a time. The page that comes back to
    // a queue that has run sends nothing, and shows no waiting row.
    pending = null;
    hold.run();
    hold.run();
    hold.run();
    await advance(POLL_MS);
    expect(turnBodies()).toHaveLength(0);
    expect(screen.queryByText(WAITING)).toBeNull();
  });

  it("gives back the text of a message the hold dropped, and sends it again", async () => {
    const empty = () => json({ messages: [], nextBefore: null, pending: null });
    const { turnBodies } = backend(empty, "the answer", [], [
      { id: "h0", text: "the important thing", at: "2026-01-01T02:00:00Z" },
    ]);
    open();
    await advance(0);
    // The words of the message are on screen, not only a toast with a count.
    expect(screen.getByText("the important thing")).toBeTruthy();
    expect(screen.getByText("A waiting message was not sent — its text is below")).toBeTruthy();
    expect(turnBodies()).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "Send again: the important thing" }));
    await advance(0);
    // One action sends the same words as a new turn.
    expect(turnBodies()).toEqual([{ text: "the important thing" }]);
    expect(screen.queryByRole("button", { name: "Send again: the important thing" })).toBeNull();
  });

  it("names the limit of a turn that ran past it, and gives the message back", async () => {
    const enc = new TextEncoder();
    // The line core writes for a turn that passed `inference.timeout_seconds`.
    const LINE = "That turn ran past its limit of 600 seconds and stopped.";
    const MESSAGE = "look into the pipeline";
    // The hold core keeps: the turn ends past its limit, so the words of the
    // person are a dropped message of the thread, given back once.
    let dropped: { id: string; text: string; at: string }[] = [];
    // The thread as core has it after the turn: the message, and the one line
    // that names the limit.
    let thread: Row[] = [];
    const fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), "http://test");
      if (url.pathname.endsWith("/history")) {
        return json({ messages: rows(thread), nextBefore: null, pending: null });
      }
      if (url.pathname.includes("/held")) {
        const list = dropped;
        dropped = [];
        return json({ held: [], dropped: list });
      }
      if (init?.method === "POST") {
        const { text } = JSON.parse(String(init.body)) as { text: string };
        dropped = [{ id: "h1", text, at: "2026-01-01T10:00:00Z" }];
        thread = [
          { id: 1, role: "person", text },
          { id: 2, role: "joshua", text: LINE, status: "failed" },
        ];
        const done = { turn_id: "t-9", text: LINE, tools: [], timed_out: true };
        return new Response(enc.encode(`event: done\ndata: ${JSON.stringify(done)}\n\n`), {
          status: 200,
        });
      }
      return json({ error: "not found" }, 404);
    });
    vi.stubGlobal("fetch", fetch);
    open();
    await advance(0);
    write(MESSAGE);
    await advance(0);

    await advance(0);

    // One line in the thread says what happened, and it is not the generic one.
    expect(screen.getByText(LINE)).toBeTruthy();
    expect(screen.queryByText(FAILED_REPLY)).toBeNull();
    // The message is not lost with the turn: its words are a row of their own,
    // with the two actions.
    expect(screen.getByRole("button", { name: `Send again: ${MESSAGE}` })).toBeTruthy();
    expect(
      screen.getByRole("button", { name: `Discard the message that was not sent: ${MESSAGE}` }),
    ).toBeTruthy();
  });

  it("shows the generic sentence for a failure with no reason, and keeps no message", async () => {
    let thread: Row[] = [];
    const { release } = backend(
      () => json({ messages: rows(thread), nextBefore: null, pending: null }),
      FAILED_REPLY,
    );
    open();
    await advance(0);
    write("look into the pipeline");
    await advance(0);
    thread = [
      { id: 1, role: "person", text: "look into the pipeline" },
      { id: 2, role: "joshua", text: FAILED_REPLY, status: "failed" },
    ];
    await act(async () => release());
    await advance(0);

    await advance(0);

    // The failure has no reason of its own, so the thread keeps the generic
    // sentence, and the message does not come back as a row.
    expect(screen.getByText(FAILED_REPLY)).toBeTruthy();
    expect(
      screen.queryByRole("button", { name: "Send again: look into the pipeline" }),
    ).toBeNull();
  });
});
