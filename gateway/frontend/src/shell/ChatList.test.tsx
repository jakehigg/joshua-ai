import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Workspace } from "../api/workspaces";
import ChatList, { ALL_KEY } from "./ChatList";

const FUTURE = { v7_startTransition: true, v7_relativeSplatPath: true } as const;

function json(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function ws(over: Partial<Workspace> = {}): Workspace {
  return {
    id: "w1",
    slug: "solar",
    title: "Solar install",
    owner: "alex",
    goal: "",
    notes: "",
    notes_url: "/documents/alex/ws-solar-notes",
    servers: [],
    model: null,
    notify: "none",
    agent: "",
    status: "active",
    shared: false,
    members: [],
    ...over,
  };
}

// A workspace whose thread last moved at hour `hour` of one day.
const at = (id: string, hour: number, over: Partial<Workspace> = {}) =>
  ws({
    id,
    slug: id,
    title: id,
    last_activity_at: `2026-01-01T${String(hour).padStart(2, "0")}:00:00Z`,
    ...over,
  });

function list(rows: Workspace[], at = "/chat/alex") {
  vi.stubGlobal("fetch", vi.fn(async () => json({ workspaces: rows })));
  render(
    <MemoryRouter initialEntries={[at]} future={FUTURE}>
      <ChatList chatPath="/chat/alex" />
    </MemoryRouter>,
  );
}

const names = () =>
  [...document.querySelectorAll(".v-chats .j-nav-item")].map((el) =>
    el.querySelector(".v-chat-name")?.textContent ?? el.textContent,
  );

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

describe("the list of the threads", () => {
  it("holds the normal chat, five workspaces, Show all and New workspace", async () => {
    list([at("a", 1), at("b", 2), at("c", 3), at("d", 4), at("e", 5), at("f", 6), at("g", 7)]);
    await waitFor(() => expect(screen.getByRole("link", { name: "g" })).toBeTruthy());
    // The newest activity first, five of them, with the normal chat above and
    // the two rows below.
    expect(names()).toEqual(["Chat", "g", "f", "e", "d", "c", "Show all", "+ New workspace"]);
    expect(screen.getByRole("link", { name: "Chat" }).getAttribute("href")).toBe("/chat/alex");
    // The link of a workspace is its permanent address, its id.
    expect(screen.getByRole("link", { name: "g" }).getAttribute("href")).toBe("/chat/w/g");
    expect(screen.getByRole("link", { name: "+ New workspace" }).getAttribute("href")).toBe(
      "/chat/alex?new=1",
    );
  });

  it("shows every active workspace on Show all, and folds back on Show less", async () => {
    list([at("a", 1), at("b", 2), at("c", 3), at("d", 4), at("e", 5), at("f", 6)]);
    await waitFor(() => expect(screen.getByRole("link", { name: "f" })).toBeTruthy());
    expect(screen.queryByRole("link", { name: "a" })).toBeNull();
    const more = screen.getByRole("button", { name: "Show all" });
    fireEvent.click(more);
    expect(names()).toEqual(["Chat", "f", "e", "d", "c", "b", "a", "Show less", "+ New workspace"]);
    fireEvent.click(screen.getByRole("button", { name: "Show less" }));
    expect(screen.queryByRole("link", { name: "a" })).toBeNull();
  });

  it("puts the workspace a message arrived in at the top", async () => {
    list([at("a", 1), at("b", 2)]);
    await waitFor(() => expect(screen.getByRole("link", { name: "b" })).toBeTruthy());
    expect(names()).toEqual(["Chat", "b", "a", "+ New workspace"]);
    cleanup();

    // A message in `a` moves the activity of its thread, so `a` is first. The
    // last edit of each row says the opposite, and the order never reads it.
    list([
      at("a", 3, { updated_at: "2026-01-01T01:00:00Z" }),
      at("b", 2, { updated_at: "2026-01-01T10:00:00Z" }),
    ]);
    await waitFor(() => expect(screen.getByRole("link", { name: "a" })).toBeTruthy());
    expect(names()).toEqual(["Chat", "a", "b", "+ New workspace"]);
  });

  it("keeps a paused workspace in the list and leaves every archived one out", async () => {
    list([
      at("a", 1),
      at("b", 2, { status: "paused" }),
      ...[3, 4, 5, 6, 7, 8, 9, 10, 11, 12].map((hour) =>
        at(`c${hour}`, hour, { status: "archived" }),
      ),
    ]);
    await waitFor(() => expect(screen.getByRole("link", { name: "a" })).toBeTruthy());
    // A paused workspace is a thread a person still reads and writes in. The
    // ten closed ones are on the Profile page, and no row and no control of
    // the list reaches them, so the two open threads need no "Show all".
    expect(names()).toEqual(["Chat", "b", "a", "+ New workspace"]);
    expect(screen.queryByRole("button", { name: "Show all" })).toBeNull();
    expect(screen.queryByText(/archived/i)).toBeNull();
  });

  it("shows one row for a person with ten archived workspaces and one active one", async () => {
    list([
      at("live", 1),
      ...[2, 3, 4, 5, 6, 7, 8, 9, 10, 11].map((hour) =>
        at(`old${hour}`, hour, { status: "archived" }),
      ),
    ]);
    await waitFor(() => expect(screen.getByRole("link", { name: "live" })).toBeTruthy());
    expect(names()).toEqual(["Chat", "live", "+ New workspace"]);
  });

  it("shows the workspace on screen, however old it is", async () => {
    list(
      [at("a", 1), at("b", 2), at("c", 3), at("d", 4), at("e", 5), at("f", 6)],
      "/chat/w/a",
    );
    await waitFor(() => expect(screen.getByRole("link", { name: "f" })).toBeTruthy());
    // The oldest of the six, and the thread on screen: it stands at the end of
    // the five.
    expect(names()).toEqual(["Chat", "f", "e", "d", "c", "b", "a", "Show all", "+ New workspace"]);
    expect(screen.getByRole("link", { name: "a" }).getAttribute("aria-current")).toBe("page");
  });

  it("marks a paused workspace on screen by its slug address", async () => {
    list([at("a", 1, { status: "paused", owner: "alex" })], "/chat/w/alex/a");
    await waitFor(() => expect(screen.getByRole("link", { name: "a" })).toBeTruthy());
    expect(screen.getByRole("link", { name: "a" }).getAttribute("aria-current")).toBe("page");
  });

  it("holds no row for the archived workspace on screen", async () => {
    list([at("a", 1), at("b", 2, { status: "archived", owner: "alex" })], "/chat/w/alex/b");
    await waitFor(() => expect(screen.getByRole("link", { name: "a" })).toBeTruthy());
    expect(names()).toEqual(["Chat", "a", "+ New workspace"]);
  });

  it("keeps Show all open after a reload", async () => {
    list([at("a", 1), at("b", 2), at("c", 3), at("d", 4), at("e", 5), at("f", 6)]);
    await waitFor(() => expect(screen.getByRole("link", { name: "f" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Show all" }));
    expect(window.localStorage.getItem(ALL_KEY)).toBe("1");
    cleanup();
    list([at("a", 1), at("b", 2), at("c", 3), at("d", 4), at("e", 5), at("f", 6)]);
    await waitFor(() => expect(screen.getByRole("link", { name: "a" })).toBeTruthy());
    expect(screen.getByRole("button", { name: "Show less" })).toBeTruthy();
  });

  it("marks the thread on screen, and only that one", async () => {
    list([ws({ id: "w1", title: "Solar install" })]);
    await waitFor(() => expect(screen.getByRole("link", { name: "Solar install" })).toBeTruthy());
    expect(screen.getByRole("link", { name: "Chat" }).getAttribute("aria-current")).toBe("page");
    expect(
      screen.getByRole("link", { name: "Solar install" }).getAttribute("aria-current"),
    ).toBeNull();
  });

  it("carries the shared mark, the charm and the count in one group at the right edge", async () => {
    list([
      ws({
        shared: true,
        members: ["mia"],
        unread: 3,
        charm: { state: "working", reason: "developer task running" },
      }),
      ws({ id: "w2", title: "Trip" }),
    ]);
    const link = await waitFor(() => screen.getByRole("link", { name: /Solar install/ }));
    expect(link.querySelector(".v-chat-name")?.textContent).toBe("Solar install");
    const marks = link.querySelector(".v-chat-marks") as HTMLElement;
    expect([...marks.children].map((el) => el.className.split(" ")[0])).toEqual([
      "shared-mark",
      "work-charm",
      "v-chat-unread",
    ]);
    expect(link.querySelector(".v-chat-unread")?.textContent).toBe("3");
    // A thread with nothing unread carries no count at all.
    expect(screen.getByRole("link", { name: "Trip" }).querySelector(".v-chat-unread")).toBeNull();
  });
});
