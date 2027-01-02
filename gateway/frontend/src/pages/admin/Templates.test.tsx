import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import App, { NOT_THE_OWNER } from "../../App";
import type { Session } from "../../shell/Shell";
import { linesOf, warningOf, type AdminTemplates } from "./Templates";

/** The owner who writes the templates, and a member who may not. */
function session(role: string): Session {
  return {
    person: { id: "mira", name: "Mira", role },
    anonymous: false,
    sections: [{ key: "wiki", label: "Wiki", path: "/wiki/" }],
    chat_url: "/chat/mira",
    timezone: "America/New_York",
    max_file_bytes: 26214400,
  };
}

/** Two invented templates, the servers of the instance, and one agent. */
const TEMPLATES: AdminTemplates = {
  templates: [
    {
      name: "Code review",
      description: "One repository and the review rules.",
      agent: "reviewer",
      servers: ["tasks"],
      repositories: ["gitlab.example.test/{person}/games"],
      notes: "## Rules\n- ask first",
      notify: "questions",
      title: "Review",
      workspaces: 3,
    },
    {
      name: "Meal plan",
      description: "",
      agent: "",
      servers: [],
      repositories: [],
      notes: "",
      notify: null,
      title: "",
      workspaces: 0,
    },
  ],
  servers: [
    { name: "tasks", description: "Tasks and projects", usable: true },
    { name: "admin-only", description: "admin-only", usable: false },
  ],
  agents: [{ slug: "reviewer", name: "Reviewer", description: "Reads a diff." }],
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/**
 * The session of the person, the templates, and every write of the page. The
 * list it gives back holds the address and the body of each write.
 */
function stubRoutes(
  role: string,
  templates: AdminTemplates = TEMPLATES,
  write: Response | null = null,
) {
  const sent: { path: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (path: string, init?: RequestInit) => {
    if (path === "/api/v1/session") {
      return Promise.resolve(json(session(role)));
    }
    if (path === "/api/v1/admin/templates" && init?.method !== "POST") {
      return Promise.resolve(json(templates));
    }
    if (path.startsWith("/api/v1/admin/templates")) {
      sent.push({ path, body: init?.body === undefined ? null : JSON.parse(String(init.body)) });
      return Promise.resolve(write === null ? json({ template: {} }) : write.clone());
    }
    return Promise.resolve(json({ links: [] }));
  });
  return sent;
}

function app(address = "/admin/templates") {
  return render(
    <MemoryRouter initialEntries={[address]}>
      <App />
    </MemoryRouter>,
  );
}

/** The row of one template of the table. */
function row(name: string): HTMLElement {
  return screen.getByText(name).closest("tr") as HTMLElement;
}

/** One field of the editor, by the name it carries. */
function field(name: string): HTMLInputElement {
  return document.querySelector(`[name="${name}"]`) as HTMLInputElement;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the admin Templates section", () => {
  it("lists each template with its servers and how many workspaces it made", async () => {
    stubRoutes("owner");

    app();

    expect(await screen.findByText("Code review")).toBeDefined();
    const review = within(row("Code review"));
    expect(review.getByText("tasks")).toBeDefined();
    expect(review.getByText("3")).toBeDefined();
    expect(review.getByText("One repository and the review rules.")).toBeDefined();
    // A template with no server says so in words.
    expect(within(row("Meal plan")).getByText("none")).toBeDefined();
  });

  it("makes a template with an agent, servers, a repository and start notes", async () => {
    const sent = stubRoutes("owner");

    app();

    expect(await screen.findByText("Code review")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Add a template" }));
    const dialog = within(screen.getByRole("dialog", { name: "Add a template" }));
    fireEvent.change(field("name"), { target: { value: " Games " } });
    fireEvent.change(field("description"), { target: { value: "A game of my own." } });
    fireEvent.change(field("title"), { target: { value: "A new game" } });
    fireEvent.change(field("agent"), { target: { value: "reviewer" } });
    fireEvent.change(field("notify"), { target: { value: "questions" } });
    fireEvent.click(field("server-tasks"));
    fireEvent.change(field("repositories"), {
      target: { value: "gitlab.example.test/{person}/games\n\n" },
    });
    fireEvent.change(field("notes"), { target: { value: "## Rules\n- the rules of {person}" } });
    fireEvent.click(dialog.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(sent).toEqual([
        {
          path: "/api/v1/admin/templates",
          body: {
            name: "Games",
            description: "A game of my own.",
            title: "A new game",
            agent: "reviewer",
            notify: "questions",
            servers: ["tasks"],
            repositories: ["gitlab.example.test/{person}/games"],
            notes: "## Rules\n- the rules of {person}",
          },
        },
      ]),
    );
  });

  it("warns about a server that no member may use, and saves all the same", async () => {
    const sent = stubRoutes("owner");

    app();

    expect(await screen.findByText("Code review")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Add a template" }));
    fireEvent.change(field("name"), { target: { value: "Closed" } });
    fireEvent.click(field("server-admin-only"));

    expect(screen.getByText(/No person outside the admins/).textContent).toContain("admin-only");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent.map((call) => (call.body as { servers: string[] }).servers)).toEqual([
      ["admin-only"],
    ]);
  });

  it("opens a template in the editor with every field it holds", async () => {
    stubRoutes("owner");

    app();

    expect(await screen.findByText("Code review")).toBeDefined();
    fireEvent.click(within(row("Code review")).getByRole("button", { name: "Edit" }));

    expect(screen.getByRole("dialog", { name: "Edit the template" })).toBeDefined();
    expect(field("name").value).toEqual("Code review");
    expect(field("title").value).toEqual("Review");
    expect(field("agent").value).toEqual("reviewer");
    expect(field("notify").value).toEqual("questions");
    expect(field("server-tasks").checked).toBe(true);
    expect(field("repositories").value).toEqual("gitlab.example.test/{person}/games");
    expect(field("notes").value).toEqual("## Rules\n- ask first");
  });

  it("changes a template under its own name", async () => {
    const sent = stubRoutes("owner");

    app();

    expect(await screen.findByText("Code review")).toBeDefined();
    fireEvent.click(within(row("Code review")).getByRole("button", { name: "Edit" }));
    fireEvent.change(field("description"), { target: { value: "Another line." } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(sent).toEqual([
        {
          path: "/api/v1/admin/templates/Code%20review",
          body: {
            name: "Code review",
            description: "Another line.",
            title: "Review",
            agent: "reviewer",
            notify: "questions",
            servers: ["tasks"],
            repositories: ["gitlab.example.test/{person}/games"],
            notes: "## Rules\n- ask first",
          },
        },
      ]),
    );
  });

  it("deletes a template once the owner says so, and says the workspaces stay", async () => {
    const sent = stubRoutes("owner");

    app();

    expect(await screen.findByText("Code review")).toBeDefined();
    fireEvent.click(within(row("Code review")).getByRole("button", { name: "Delete" }));
    // The row asks first, and nothing is sent until the second Delete.
    expect(sent).toEqual([]);
    expect(screen.getByText(/The workspaces made from it stay as they are/)).toBeDefined();
    fireEvent.click(
      screen.getByText(/Delete Code review\?/).querySelector("button") as HTMLElement,
    );

    await waitFor(() =>
      expect(sent).toEqual([
        { path: "/api/v1/admin/templates/Code%20review/remove", body: {} },
      ]),
    );
  });

  it("says what the route answered when a save is refused", async () => {
    const sent = stubRoutes("owner", TEMPLATES, json({ detail: "A template called X exists." }, 409));

    app();

    expect(await screen.findByText("Code review")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Add a template" }));
    fireEvent.change(field("name"), { target: { value: "X" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("A template called X exists.")).toBeDefined();
    expect(sent).toHaveLength(1);
  });

  it("says that an instance with no template has none", async () => {
    stubRoutes("owner", { ...TEMPLATES, templates: [] });

    app();

    expect(await screen.findByText(/no workspace template yet/)).toBeDefined();
  });

  it("tells a member that the admin pages are the owner's", async () => {
    stubRoutes("member");

    app();

    expect(await screen.findByText(NOT_THE_OWNER)).toBeDefined();
    expect(screen.queryByText("Code review")).toBeNull();
  });
});

describe("the helpers of the Templates page", () => {
  it("names every picked server that no member may use", () => {
    const known = TEMPLATES.servers;
    expect(warningOf(["tasks"], known)).toEqual("");
    expect(warningOf(["tasks", "admin-only"], known)).toContain("admin-only");
    // A server the instance no longer declares is one no member may use.
    expect(warningOf(["gone"], known)).toContain("gone");
  });

  it("reads the repositories a line at a time, with no empty line", () => {
    expect(linesOf(" a/b/c \n\n  \nd/e/f\n")).toEqual(["a/b/c", "d/e/f"]);
    expect(linesOf("")).toEqual([]);
  });
});
