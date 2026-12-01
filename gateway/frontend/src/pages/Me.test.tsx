import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Workspace } from "../api/workspaces";
import Me, { type MePerson } from "./Me";
import type { Session } from "../shell/Shell";

const SESSION: Session = {
  person: { id: "alex", name: "Alex", role: "member" },
  anonymous: false,
  sections: [{ key: "wiki", label: "Wiki", path: "/wiki/" }],
  chat_url: "/chat/alex",
  timezone: "America/New_York",
  max_file_bytes: 26214400,
};

const ME: MePerson = {
  person: { id: "alex", name: "Alex", role: "member" },
  profile_url: "/wiki/people/alex.md",
  attachments: [{ path: "2026/11/photo.jpg", url: "/attachments/2026/11/photo.jpg" }],
};

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    headers: { "Content-Type": "application/json" },
  });
}

// One closed workspace of the person, closed on the day `day`.
function closed(id: string, day: string, over: Partial<Workspace> = {}): Workspace {
  return {
    id,
    slug: id,
    title: id,
    owner: "alex",
    goal: "",
    notes: "",
    notes_url: `/documents/alex/ws-${id}-notes`,
    servers: [],
    model: null,
    notify: "none",
    agent: "",
    status: "archived",
    shared: false,
    members: [],
    archived_at: `${day}T09:00:00Z`,
    last_activity_at: `${day}T08:00:00Z`,
    ...over,
  };
}

function stubRoutes(me: MePerson, workspaces: Workspace[] = []): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn((path: string) => {
    if (path === "/api/v1/me") {
      return Promise.resolve(json(me));
    }
    if (path === "/api/v1/workspaces") {
      return Promise.resolve(json({ workspaces }));
    }
    if (path.startsWith("/api/v1/workspaces/")) {
      return Promise.resolve(json({ ...workspaces[0], status: "active" }));
    }
    return Promise.resolve(json(SESSION));
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function page() {
  return render(
    <MemoryRouter initialEntries={["/me"]}>
      <Me />
    </MemoryRouter>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the page of the person", () => {
  it("shows the name, the profile, the journal and the attachments", async () => {
    stubRoutes(ME);

    page();

    const title = await screen.findByText("Alex");
    expect(title.className).toEqual("j-doc-title");
    expect(screen.getByText("profile").getAttribute("href")).toEqual("/wiki/people/alex.md");
    expect(screen.getByText("journal").getAttribute("href")).toEqual("/journal");
    expect(document.querySelector("p.j-meta")).not.toBeNull();
    expect(screen.getByText("attachments")).toBeDefined();
    expect(screen.getByText("2026/11/photo.jpg").getAttribute("href")).toEqual(
      "/attachments/2026/11/photo.jpg",
    );
    expect(document.title).toEqual("Alex");
  });

  it("says there is nothing yet when the person has no attachment", async () => {
    stubRoutes({ ...ME, attachments: [] });

    page();

    expect(await screen.findByText("attachments")).toBeDefined();
    expect(screen.getByText("nothing yet.")).toBeDefined();
  });

  it("lists every archived workspace, counts them, and links each thread", async () => {
    const rows = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((n) =>
      closed(`old-${n}`, `2026-11-${String(n + 10).padStart(2, "0")}`),
    );
    stubRoutes(ME, [...rows, closed("live", "2026-11-01", { status: "active", title: "Solar" })]);

    page();

    // The count is the number of closed workspaces, and the active one is in
    // neither the count nor the list.
    expect(await screen.findByText("archived workspaces (10)")).toBeDefined();
    expect(screen.queryByRole("link", { name: "Solar" })).toBeNull();
    const links = [...document.querySelectorAll(".v-archived a")];
    expect(links.map((el) => el.textContent)).toEqual(rows.map((w) => w.title).reverse());
    // Each row opens the thread of that workspace, at its permanent address.
    expect(links[0]?.getAttribute("href")).toEqual("/chat/w/old-10");
    // Each row says the day the workspace was closed.
    expect(screen.getByText("archived 2026-11-20")).toBeDefined();
  });

  it("says there is no archived workspace when the person closed none", async () => {
    stubRoutes(ME, [closed("live", "2026-11-01", { status: "active" })]);

    page();

    expect(await screen.findByText("archived workspaces (0)")).toBeDefined();
    expect(screen.getByText("no archived workspace.")).toBeDefined();
  });

  it("opens an archived workspace again from the list", async () => {
    const fetchMock = stubRoutes(ME, [closed("old-1", "2026-11-20")]);

    page();

    fireEvent.click(await screen.findByRole("button", { name: "Unarchive" }));

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([path, init]) =>
            path === "/api/v1/workspaces/old-1" &&
            (init as RequestInit).method === "PATCH" &&
            (init as RequestInit).body === JSON.stringify({ status: "active" }),
        ),
      ).toBe(true),
    );
  });

  it("gives the anonymous person no profile link and no attachments", async () => {
    stubRoutes({
      person: { id: "anonymous", name: "anonymous", role: "member" },
      profile_url: null,
      attachments: [],
    });

    page();

    expect(await screen.findByText("journal")).toBeDefined();
    expect(screen.queryByText("profile")).toBeNull();
    expect(screen.queryByText("attachments")).toBeNull();
    expect(screen.queryByText(/archived workspaces/)).toBeNull();
  });

  it("says what went wrong when the viewer refuses", async () => {
    vi.stubGlobal(
      "fetch",
      // A Response gives its body once, and the page reads more than one
      // route, so each call needs one of its own.
      vi.fn(() =>
        Promise.resolve(
          new Response(JSON.stringify({ error: "forbidden" }), {
            status: 403,
            headers: { "Content-Type": "application/json" },
          }),
        ),
      ),
    );

    page();

    const line = await screen.findByText("forbidden");
    expect(line.className).toEqual("j-error");
  });
});
