import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NEW_WORKSPACE_PATH, type Workspace, type WorkspaceItem } from "../api/workspaces";
import { SessionContext, type Session } from "../shell/Shell";
import { ChatPage, WorkspaceLink, WorkspacePage } from "./ChatPage";
import { DocumentPanelProvider, useDocumentPanelState } from "./DocumentPanel";
import { scrollFieldIntoView } from "./GrowTextarea";
import { GROUPS_KEY, ItemPanel, UNDO_MS, orderItems } from "./ItemPanel";
import { NewWorkspacePage, NO_TEMPLATE } from "./NewWorkspacePage";
import { validPerson } from "./people";
import { WorkspaceHeader } from "./WorkspaceHeader";

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function ws(over: Partial<Workspace> = {}): Workspace {
  return {
    id: "w1",
    slug: "solar",
    title: "Solar install",
    owner: "alex",
    goal: "Pick an installer",
    notes: "",
    notes_url: "/documents/alex/ws-solar-notes",
    servers: ["tasks"],
    model: null,
    notify: "none",
    agent: "",
    status: "active",
    shared: false,
    members: [],
    ...over,
  };
}

function session(id: string, name: string): Session {
  return {
    person: { id, name, role: "member" },
    anonymous: false,
    sections: [],
    chat_url: `/chat/${id}`,
    timezone: "America/New_York",
    max_file_bytes: 26214400,
  };
}

function item(over: Partial<WorkspaceItem> = {}): WorkspaceItem {
  return {
    id: "i1",
    kind: "link",
    ref: "https://example.com",
    title: "Quote",
    url: "https://example.com",
    added_by: "person",
    pinned: false,
    seen: true,
    ...over,
  };
}

const OPTIONS = {
  servers: [
    { name: "tasks", description: "Tasks and projects" },
    { name: "github", description: "github" },
  ],
  // The models of the instance: the id a workspace holds, and the name a
  // person reads.
  models: [
    { id: "claude-sonnet-5", name: "sonnet" },
    { id: "model-b", name: "model-b" },
  ],
  // The agents of the library, of kind `workspace`, as core lists them.
  agents: [
    { slug: "coach", name: "Coach", description: "One next step." },
    { slug: "ste", name: "Simplified Technical English", description: "Short sentences." },
  ],
  // The people the caller may share a workspace with; the caller is not here.
  people: [{ id: "mia", name: "Mia" }],
};

type Call = { method: string; path: string; body: unknown };

// A fake viewer for the workspace routes. `routes` maps "METHOD /path" to a body.
function viewer(routes: Record<string, unknown>) {
  const calls: Call[] = [];
  const fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://test");
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    calls.push({ method, path: url.pathname, body });
    const found = routes[`${method} ${url.pathname}`];
    if (found === undefined) return json({ error: "not found" }, 404);
    return json(found);
  });
  vi.stubGlobal("fetch", fetch);
  return { calls, fetch };
}

afterEach(() => vi.unstubAllGlobals());

function Where() {
  return <output data-testid="where">{useLocation().pathname}</output>;
}

// Where the browser is, and every address it has been at, in order.
function Trail({ seen }: { seen: string[] }) {
  const { pathname } = useLocation();
  if (seen[seen.length - 1] !== pathname) seen.push(pathname);
  return <output data-testid="where">{pathname}</output>;
}

// The new workspace page at its own address. `Where` stands at every other
// address, so a test reads where the page sent the browser.
function newPage(entries: (string | { pathname: string; state: unknown })[] = [NEW_WORKSPACE_PATH]) {
  return render(
    <SessionContext.Provider value={session("alex", "Alex")}>
      <MemoryRouter initialEntries={entries}>
        <Routes>
          <Route path={NEW_WORKSPACE_PATH} element={<NewWorkspacePage />} />
          <Route path="*" element={<Where />} />
        </Routes>
      </MemoryRouter>
    </SessionContext.Provider>,
  );
}

describe("the new workspace page", () => {
  it("creates a workspace with the picked model and servers, then opens it", async () => {
    const { calls } = viewer({
      "GET /api/v1/workspaces/options": OPTIONS,
      "POST /api/v1/workspaces": ws({ slug: "thanksgiving", title: "Thanksgiving" }),
    });
    newPage();
    await screen.findByText("Tasks and projects");

    const create = screen.getByRole("button", { name: "Create" }) as HTMLButtonElement;
    expect(create.disabled).toBe(true); // a title is required
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: " Thanksgiving " } });
    fireEvent.change(screen.getByLabelText("Goal (optional)"), { target: { value: "A meal for 8" } });
    fireEvent.change(screen.getByLabelText("Model"), { target: { value: "model-b" } });
    fireEvent.click(screen.getByLabelText(/tasks/));
    fireEvent.click(create);

    // The page opens the workspace it made, at the permanent address.
    expect((await screen.findByTestId("where")).textContent).toBe("/chat/w/w1");
    const post = calls.find((c) => c.method === "POST");
    expect(post?.body).toEqual({
      title: "Thanksgiving",
      goal: "A meal for 8",
      model: "model-b",
      servers: ["tasks"],
    });
  });

  it("is a page of the viewer: the crumbs, the app bar, and no sheet of its own", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    newPage();
    await screen.findByText("Tasks and projects");
    const crumbs = document.querySelector("nav.j-crumbs") as HTMLElement;
    expect(crumbs.textContent).toContain("Chat");
    expect(crumbs.textContent).toContain("New workspace");
    expect(crumbs.querySelector("a")?.getAttribute("href")).toBe("/chat/alex");
    expect(screen.getByRole("heading", { name: "New workspace" })).toBeTruthy();
    // The app bar of every page stands above it, and the page scrolls: the
    // content column of the chat screen fills and this one does not.
    expect(document.querySelector("header.j-appbar")).not.toBeNull();
    expect(document.querySelector("main.j-content.fill")).toBeNull();
    expect(document.querySelector(".ws-overlay")).toBeNull();
    expect(document.querySelector(".ws-body")).toBeNull();
    // Cancel and Create stand together in the footer of the form.
    const footer = document.querySelector(".v-ws-actions") as HTMLElement;
    expect(footer.contains(screen.getByRole("button", { name: "Cancel" }))).toBe(true);
    expect(footer.contains(screen.getByRole("button", { name: "Create" }))).toBe(true);
  });

  it("keeps the place of the page when a server is ticked", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    // jsdom lays nothing out, so what a test reads is the ask: a tick asks the
    // browser for no scroll at all, and the page stays where the person left it.
    const intoView = vi.fn();
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      value: intoView,
      configurable: true,
      writable: true,
    });
    const scrollTo = vi.fn();
    vi.stubGlobal("scrollTo", scrollTo);
    newPage();
    await screen.findByText("Tasks and projects");
    const list = document.querySelector(".ws-server-grid");
    const box = screen.getByLabelText(/tasks/);
    // A scroll of a field waits for the keyboard of a phone, so the test runs
    // every timer the tick leaves behind before it reads the asks.
    vi.useFakeTimers();
    try {
      // A browser gives the box the focus and then ticks it, so the test does
      // both: a focus handler that scrolls is the way the place was lost.
      act(() => box.focus());
      fireEvent.click(box);
      act(() => {
        vi.runOnlyPendingTimers();
      });

      expect(ticked(/tasks/)).toBe(true);
      // The same nodes: the tick changes the state of the box and remounts
      // neither the list nor the box, so nothing scrolls back to the top.
      expect(document.querySelector(".ws-server-grid")).toBe(list);
      expect(screen.getByLabelText(/tasks/)).toBe(box);
      expect(intoView).not.toHaveBeenCalled();
      expect(scrollTo).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it("goes back to the page the person came from on Cancel", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    newPage([{ pathname: NEW_WORKSPACE_PATH, state: { from: "/chat/w/w3" } }]);
    await screen.findByText("Tasks and projects");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect((await screen.findByTestId("where")).textContent).toBe("/chat/w/w3");
  });

  it("goes to the chat on Cancel when no page is behind it", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    newPage();
    await screen.findByText("Tasks and projects");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect((await screen.findByTestId("where")).textContent).toBe("/chat/alex");
  });

  it("lists each model of the instance beside Default, by the name a person reads", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    newPage();
    const field = (await screen.findByLabelText("Model")) as HTMLSelectElement;
    await waitFor(() => expect(field.options.length).toBe(3));
    // Default is the empty value: the workspace runs on the model of the instance.
    expect([...field.options].map((o) => [o.value, o.text])).toEqual([
      ["", "Default"],
      ["claude-sonnet-5", "sonnet"],
      ["model-b", "model-b"],
    ]);
    expect(field.value).toBe("");
  });

  it("picks an agent on the create, and sends none for no agent", async () => {
    const { calls } = viewer({
      "GET /api/v1/workspaces/options": OPTIONS,
      "POST /api/v1/workspaces": ws({ slug: "docs", title: "Docs", agent: "ste" }),
    });
    newPage();
    const field = (await screen.findByLabelText("Agent")) as HTMLSelectElement;
    // The default is no agent, and Joshua writes as he does everywhere else.
    expect(field.value).toBe("");
    expect([...field.options].map((o) => o.textContent)).toEqual([
      "No agent",
      "Coach",
      "Simplified Technical English",
    ]);

    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Docs" } });
    fireEvent.change(field, { target: { value: "ste" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      title: "Docs",
      agent: "ste",
      servers: [],
    });
  });

  it("shows the refusal and stays on the page", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    newPage();
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "X" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    expect((await screen.findByRole("alert")).textContent).toContain("not found");
    expect(screen.queryByTestId("where")).toBeNull();
  });

  it("shares a workspace with the people picked, and shows the address it takes", async () => {
    const { calls } = viewer({
      "GET /api/v1/workspaces/options": OPTIONS,
      "POST /api/v1/workspaces": ws({ slug: "thanksgiving", title: "Thanksgiving", shared: true, members: ["mia"] }),
    });
    newPage();
    await screen.findByText("Tasks and projects");

    // The people and the address show only when the workspace is shared.
    expect(screen.queryByLabelText("Mia")).toBeNull();
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Thanksgiving" } });
    fireEvent.click(screen.getByLabelText("Shared"));
    expect(screen.getByText(/\/chat\/w\/shared\/thanksgiving/)).toBeTruthy();

    // Shared with nobody is not a workspace: Create waits for a person.
    const create = screen.getByRole("button", { name: "Create" }) as HTMLButtonElement;
    expect(create.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("Mia"));
    expect(create.disabled).toBe(false);
    fireEvent.click(create);

    expect((await screen.findByTestId("where")).textContent).toBe("/chat/w/w1");
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      title: "Thanksgiving",
      servers: [],
      members: ["mia"],
    });
  });

  it("says that the slug of a shared workspace is taken, and asks for another title", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input), "http://test");
        if ((init?.method ?? "GET") === "POST") {
          return json({ error: "the slug thanksgiving is taken", slug: "thanksgiving" }, 409);
        }
        return url.pathname.endsWith("/options") ? json(OPTIONS) : json({ error: "not found" }, 404);
      }),
    );
    newPage();
    await screen.findByText("Tasks and projects");
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Thanksgiving" } });
    fireEvent.click(screen.getByLabelText("Shared"));
    fireEvent.click(screen.getByLabelText("Mia"));
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    expect((await screen.findByRole("alert")).textContent).toBe(
      "A shared workspace called thanksgiving exists. Pick another title.",
    );
    expect(screen.queryByTestId("where")).toBeNull();
  });

  // The default servers of the instance: the owner's setting, which core has
  // already kept to the servers this person may use. `mia` may use `github`
  // and not `tasks`, so a shared workspace with her in it narrows the
  // pre-pick, which is the rule the create applies.
  const WITH_DEFAULTS = {
    ...OPTIONS,
    default_servers: ["tasks"],
    people: [{ id: "mia", name: "Mia", servers: ["github"] }],
  };

  const ticked = (name: RegExp) => (screen.getByLabelText(name) as HTMLInputElement).checked;

  it("starts with the default servers of the instance, and a change in the dialog wins", async () => {
    const { calls } = viewer({
      "GET /api/v1/workspaces/options": WITH_DEFAULTS,
      "POST /api/v1/workspaces": ws({ slug: "thanksgiving", title: "Thanksgiving" }),
    });
    newPage();
    await screen.findByText("Tasks and projects");
    expect(ticked(/tasks/)).toBe(true);
    expect(ticked(/github/)).toBe(false);

    // The person unticks the default one and ticks another: that is what the
    // create sends.
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Thanksgiving" } });
    fireEvent.click(screen.getByLabelText(/tasks/));
    fireEvent.click(screen.getByLabelText(/github/));
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      title: "Thanksgiving",
      servers: ["github"],
    });
  });

  it("keeps the pre-pick to the servers every person of a shared workspace may use", async () => {
    viewer({ "GET /api/v1/workspaces/options": WITH_DEFAULTS });
    newPage();
    await screen.findByText("Tasks and projects");
    expect(ticked(/tasks/)).toBe(true);

    fireEvent.click(screen.getByLabelText("Shared"));
    fireEvent.click(screen.getByLabelText("Mia"));
    await waitFor(() => expect(ticked(/tasks/)).toBe(false));

    // Nobody else in it: the pre-pick is the whole default set again.
    fireEvent.click(screen.getByLabelText("Mia"));
    await waitFor(() => expect(ticked(/tasks/)).toBe(true));
  });

  it("pre-picks nothing when the owner has set no default", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    newPage();
    await screen.findByText("Tasks and projects");
    expect(ticked(/tasks/)).toBe(false);
    expect(ticked(/github/)).toBe(false);
  });

  // The templates this person may use, as the server filtered them. The
  // repositories and the notes of a template stay on the server.
  const TEMPLATES = {
    templates: [
      {
        name: "Code review",
        description: "One repository and the review rules.",
        agent: "ste",
        servers: ["github"],
        repositories: ["gitlab.example.test/{person}/games"],
        notes: "## Rules",
        notify: "questions" as const,
        title: "Review",
      },
    ],
  };

  it("starts from a template: it fills each field and names the template on the create", async () => {
    const { calls } = viewer({
      "GET /api/v1/workspaces/options": WITH_DEFAULTS,
      "GET /api/v1/workspaces/templates": TEMPLATES,
      "POST /api/v1/workspaces": ws({ slug: "review", title: "Review" }),
    });
    newPage();
    await screen.findByText("Tasks and projects");

    // "No template" is the first row, and the page starts there.
    const none = screen.getByLabelText(new RegExp(NO_TEMPLATE)) as HTMLInputElement;
    expect(none.checked).toBe(true);
    expect(screen.getByText("One repository and the review rules.")).toBeDefined();
    expect(ticked(/tasks/)).toBe(true);

    fireEvent.click(screen.getByLabelText(/Code review/));
    // The pick fills the title, the agent, the servers and the notify setting.
    expect((screen.getByLabelText("Title") as HTMLInputElement).value).toBe("Review");
    expect((screen.getByLabelText("Agent") as HTMLSelectElement).value).toBe("ste");
    expect((screen.getByLabelText("Messages to your phone") as HTMLSelectElement).value).toBe(
      "questions",
    );
    expect(ticked(/github/)).toBe(true);
    expect(ticked(/tasks/)).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      title: "Review",
      agent: "ste",
      notify: "questions",
      servers: ["github"],
      template: "Code review",
    });
  });

  it("lists each template as one row: the name, then what it is for under it", async () => {
    viewer({
      "GET /api/v1/workspaces/options": OPTIONS,
      "GET /api/v1/workspaces/templates": TEMPLATES,
    });
    newPage();
    await screen.findByText("One repository and the review rules.");

    const rows = [...document.querySelectorAll(".v-ws-pick")] as HTMLElement[];
    // "No template" is the first row, and it carries the highlight.
    expect(rows.map((each) => each.querySelector("strong")?.textContent)).toEqual([
      NO_TEMPLATE,
      "Code review",
    ]);
    const none = rows[0] as HTMLElement;
    const row = rows[1] as HTMLElement;
    expect(none.className).toContain("picked");
    // The whole row is the label of its radio button, so a click anywhere in
    // it picks the template, and a screen reader reads one radio group.
    expect(row.tagName).toBe("LABEL");
    expect(row.querySelector(".j-list-sub")?.textContent).toBe(
      "One repository and the review rules.",
    );
    const radio = row.querySelector("input") as HTMLInputElement;
    expect(radio.type).toBe("radio");
    expect(radio.name).toBe("ws-template");

    fireEvent.click(radio);
    expect(row.className).toContain("picked");
    expect(none.className).not.toContain("picked");
    expect((none.querySelector("input") as HTMLInputElement).checked).toBe(false);
  });

  it("lets the person change a filled field, and nothing locks one", async () => {
    const { calls } = viewer({
      "GET /api/v1/workspaces/options": OPTIONS,
      "GET /api/v1/workspaces/templates": TEMPLATES,
      "POST /api/v1/workspaces": ws({ slug: "mine", title: "Mine" }),
    });
    newPage();
    await screen.findByText("Tasks and projects");

    fireEvent.click(screen.getByLabelText(/Code review/));
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Mine" } });
    fireEvent.change(screen.getByLabelText("Agent"), { target: { value: "" } });
    fireEvent.click(screen.getByLabelText(/tasks/));
    fireEvent.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      title: "Mine",
      notify: "questions",
      servers: ["github", "tasks"],
      template: "Code review",
    });
  });

  it("shows no template list when the person may use none", async () => {
    viewer({
      "GET /api/v1/workspaces/options": OPTIONS,
      "GET /api/v1/workspaces/templates": { templates: [] },
    });
    newPage();
    await screen.findByText("Tasks and projects");
    expect(screen.queryByText("Start from a template")).toBeNull();
    expect(screen.queryByLabelText(new RegExp(NO_TEMPLATE))).toBeNull();
    expect(document.querySelector(".v-ws-pick")).toBeNull();
  });
});

function Panel({ refreshKey = 0, workspace = "w1" }: { refreshKey?: number; workspace?: string }) {
  const state = useDocumentPanelState();
  return (
    <MemoryRouter>
      <DocumentPanelProvider panel={state}>
        <ItemPanel workspace={workspace} refreshKey={refreshKey} open onClose={vi.fn()} />
        <output data-testid="shown">{state.shown?.url ?? ""}</output>
      </DocumentPanelProvider>
    </MemoryRouter>
  );
}

// The titles of the rows on screen, in the order they stand in.
const rows = () =>
  [...document.querySelectorAll(".items li.item")].map(
    (row) => row.querySelector(".item-open, .item-text")?.textContent ?? "",
  );

describe("the item panel", () => {
  const items = [
    item(),
    item({ id: "i2", kind: "document", ref: "documents/alex/pie.md", title: "Pie", url: "/documents/alex/pie" }),
    item({ id: "i3", kind: "link", ref: "x", title: "Sneaky", url: "javascript:alert(1)" }),
    item({ id: "i4", kind: "wiki", ref: "w", title: "Menu notes", url: "/wiki/menu.md", pinned: true }),
  ];

  it("groups by kind and opens items in the panel, never as links", async () => {
    viewer({ "GET /api/v1/workspaces/w1/items": { items } });
    render(<Panel />);
    await screen.findByText("Quote");
    expect(screen.getByText("Links")).toBeTruthy();
    expect(screen.getByText("Documents")).toBeTruthy();
    // No item is a link: nothing here can navigate the chat tab.
    expect(document.querySelector(".items a")).toBeNull();
    expect(screen.getByRole("button", { name: "Quote" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Menu notes" })).toBeTruthy();
    // A javascript: address is text, never a button or an href.
    expect(screen.getByText("Sneaky").closest("button")).toBeNull();
    expect(document.querySelector('a[href^="javascript"]')).toBeNull();
  });

  it("narrows the list by the title or the address, with the counts and a clear button", async () => {
    viewer({ "GET /api/v1/workspaces/w1/items": { items } });
    render(<Panel />);
    await screen.findByText("Quote");
    const field = screen.getByLabelText("Filter the items");
    // No filter: every row, no count line, no clear button.
    expect(rows()).toEqual(["Pie", "Menu notes", "Quote", "Sneaky"]);
    expect(screen.queryByRole("button", { name: "Clear the filter" })).toBeNull();
    // A part of a title, in any case.
    fireEvent.change(field, { target: { value: "pI" } });
    expect(rows()).toEqual(["Pie"]);
    expect(document.querySelector(".item-filter-count")?.textContent).toBe("1 of 4");
    // A part of an address.
    fireEvent.change(field, { target: { value: "example.com" } });
    expect(rows()).toEqual(["Quote"]);
    expect(document.querySelector(".item-filter-count")?.textContent).toBe("1 of 4");
    // Nothing matches: the panel says so, and the clear button brings the
    // whole list back.
    fireEvent.change(field, { target: { value: "nothing here" } });
    expect(rows()).toEqual([]);
    expect(screen.getByText("Nothing matches.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Clear the filter" }));
    expect(rows()).toEqual(["Pie", "Menu notes", "Quote", "Sneaky"]);
    expect((field as HTMLInputElement).value).toBe("");
  });

  it("shows a photo item as a thumbnail, not the kind icon, and a PDF with the icon", async () => {
    const photo = item({
      id: "p1",
      kind: "file",
      ref: "wiki/attachments/2026/11/garden.jpg",
      title: "An e-paper display",
      url: "/api/v1/files/wiki/attachments/2026/11/garden.jpg",
    });
    const pdf = item({ id: "p2", kind: "file", ref: "wiki/attachments/bill.pdf", title: "Bill", url: "/api/v1/files/wiki/attachments/bill.pdf" });
    viewer({ "GET /api/v1/workspaces/w1/items": { items: [photo, pdf] } });
    render(<Panel />);
    await screen.findByText("An e-paper display");
    const row = screen.getByRole("button", { name: "An e-paper display" }).closest("li") as HTMLElement;
    expect(row.querySelector("img.item-thumb")?.getAttribute("src")).toBe(photo.url);
    expect(row.querySelector(".item-icon")).toBeNull();
    const pdfRow = screen.getByRole("button", { name: "Bill" }).closest("li") as HTMLElement;
    expect(pdfRow.querySelector("img.item-thumb")).toBeNull();
    expect(pdfRow.querySelector(".item-icon")).not.toBeNull();
  });

  it("opens a photo item in the image view of the panel", async () => {
    const photo = item({ id: "p1", kind: "file", ref: "a.jpg", title: "Garden bed", url: "/api/v1/files/wiki/a.jpg" });
    viewer({ "GET /api/v1/workspaces/w1/items": { items: [photo] } });
    function Both() {
      const state = useDocumentPanelState();
      return (
        <MemoryRouter>
          <DocumentPanelProvider panel={state}>
            <ItemPanel workspace="w1" refreshKey={0} open onClose={vi.fn()} />
            <output data-testid="view">{state.view?.type === "image" ? state.view.image.url : ""}</output>
          </DocumentPanelProvider>
        </MemoryRouter>
      );
    }
    render(<Both />);
    fireEvent.click(await screen.findByRole("button", { name: "Garden bed" }));
    expect(screen.getByTestId("view").textContent).toBe("/api/v1/files/wiki/a.jpg");
  });

  it("opens a document in the document panel", async () => {
    viewer({ "GET /api/v1/workspaces/w1/items": { items } });
    render(<Panel />);
    fireEvent.click(await screen.findByRole("button", { name: "Pie" }));
    expect(screen.getByTestId("shown").textContent).toBe("/documents/alex/pie");
  });

  it("shows one row for a document recorded twice, the one with a title that opens it", async () => {
    const path = "documents/alex/pie.md";
    viewer({
      "GET /api/v1/workspaces/w1/items": {
        items: [
          item({ id: "d1", kind: "plan", ref: path, title: "", url: null }),
          item({ id: "d2", kind: "document", ref: path, title: "Pie", url: "/documents/alex/pie" }),
        ],
      },
    });
    render(<Panel />);
    const row = await screen.findByRole("button", { name: "Pie" });
    expect(screen.queryByText(path)).toBeNull();
    expect(document.querySelectorAll(".items .item").length).toBe(1);
    expect(screen.queryByText("Plans")).toBeNull();
    fireEvent.click(row);
    expect(screen.getByTestId("shown").textContent).toBe("/documents/alex/pie");
  });

  it("asks the viewer for the title of a row whose only label is a path", async () => {
    viewer({
      "GET /api/v1/workspaces/w1/items": {
        items: [item({ id: "d1", kind: "document", ref: "documents/alex/pie.md", title: "documents/alex/pie.md", url: null })],
      },
      "GET /documents/alex/pie.json": { title: "Pie plan", kind: "plan", status: "", updated: "" },
    });
    render(<Panel />);
    // Until the answer comes the slug stands for the title; the path never does.
    await screen.findByRole("button", { name: "pie" });
    await screen.findByRole("button", { name: "Pie plan" });
    expect(screen.queryByText("documents/alex/pie.md")).toBeNull();
  });

  it("pins from the row menu, removes with an undo window, and adds a link behind a button", async () => {
    const { calls } = viewer({
      "GET /api/v1/workspaces/w1/items": { items: [item()] },
      "PATCH /api/v1/workspaces/w1/items/i1": item({ pinned: true }),
      "DELETE /api/v1/workspaces/w1/items/i1": {},
      "POST /api/v1/workspaces/w1/items": item({ id: "i9" }),
    });
    render(<Panel />);
    await screen.findByText("Quote");
    fireEvent.click(screen.getByRole("button", { name: "Actions for Quote" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Pin Quote" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ pinned: true });

    // Remove hides the row at once and can be undone; no call goes out.
    fireEvent.click(screen.getByRole("button", { name: "Actions for Quote" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Remove Quote" }));
    expect(screen.queryByRole("button", { name: "Quote" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(screen.getByRole("button", { name: "Quote" })).toBeTruthy();
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);

    // Left alone, the removal goes out when the time is up.
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      fireEvent.click(screen.getByRole("button", { name: "Actions for Quote" }));
      fireEvent.click(screen.getByRole("menuitem", { name: "Remove Quote" }));
      await act(async () => {
        vi.advanceTimersByTime(UNDO_MS + 50);
      });
    } finally {
      vi.useRealTimers();
    }
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE")).toBe(true));

    expect(screen.queryByLabelText("Add a link")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "+ Add link" }));
    fireEvent.change(screen.getByLabelText("Add a link"), { target: { value: "https://a.test" } });
    fireEvent.change(screen.getByLabelText("Link title"), { target: { value: "A" } });
    fireEvent.click(screen.getByRole("button", { name: "Add link" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      kind: "link",
      ref: "https://a.test",
      title: "A",
      url: "https://a.test",
    });
    expect(screen.queryByLabelText("Add a link")).toBeNull();
  });

  it("shows one line per item, with the whole title on hover, a pin mark, pinned first", async () => {
    viewer({
      "GET /api/v1/workspaces/w1/items": {
        items: [
          item({ id: "a", kind: "link", title: "A long title that gets cut", url: "https://a.test" }),
          item({ id: "b", kind: "link", title: "Pinned one", url: "https://b.test", pinned: true }),
        ],
      },
    });
    render(<Panel />);
    const long = await screen.findByRole("button", { name: "A long title that gets cut" });
    expect(long.getAttribute("title")).toBe("A long title that gets cut");
    expect(document.querySelectorAll(".item-pin").length).toBe(1);
    const rows = [...document.querySelectorAll(".item .item-open")].map((el) => el.textContent);
    expect(rows).toEqual(["Pinned one", "A long title that gets cut"]);
    // Pin and Remove are not on the row until its menu opens.
    expect(screen.queryByRole("menuitem")).toBeNull();
  });

  it("folds a group with its header, keeps that per workspace, and counts the items", async () => {
    window.localStorage.clear();
    viewer({
      "GET /api/v1/workspaces/w1/items": { items },
      "GET /api/v1/workspaces/w2/items": { items },
    });
    const { unmount } = render(<Panel />);
    await screen.findByText("Quote");
    const toggle = screen.getByRole("button", { name: /Links/ });
    expect(toggle.textContent).toContain("2");
    fireEvent.click(toggle);
    expect(screen.queryByText("Quote")).toBeNull();
    // The folded groups of that workspace alone.
    expect(JSON.parse(window.localStorage.getItem(GROUPS_KEY) ?? "{}")).toEqual({ w1: ["link"] });
    unmount();
    render(<Panel />);
    await screen.findByText("Pie");
    expect(screen.queryByText("Quote")).toBeNull();
    cleanup();
    // Another workspace keeps its own groups open.
    render(<Panel workspace="w2" />);
    expect(await screen.findByText("Quote")).toBeTruthy();
    window.localStorage.clear();
  });

  it("stands the rows pinned first, then the newest added first", () => {
    const made = (id: string, added: string, pinned = false) =>
      item({ id, title: id, ref: `https://${id}.test`, url: `https://${id}.test`, added_at: added, pinned });
    expect(
      orderItems([
        made("old", "2026-01-01T00:00:00Z"),
        made("new", "2026-01-03T00:00:00Z"),
        made("pinned", "2026-01-02T00:00:00Z", true),
        made("none", ""),
      ]).map((i) => i.id),
    ).toEqual(["pinned", "new", "old", "none"]);
  });

  it("marks the item open in the panel", async () => {
    viewer({ "GET /api/v1/workspaces/w1/items": { items } });
    render(<Panel />);
    const pie = await screen.findByRole("button", { name: "Pie" });
    expect(pie.getAttribute("aria-current")).toBeNull();
    fireEvent.click(pie);
    expect(screen.getByRole("button", { name: "Pie" }).getAttribute("aria-current")).toBe("true");
    expect(screen.getByRole("button", { name: "Menu notes" }).getAttribute("aria-current")).toBeNull();
  });

  it("reloads on a finished turn and on focus", async () => {
    const { calls } = viewer({ "GET /api/v1/workspaces/w1/items": { items: [] } });
    const { rerender } = render(<Panel />);
    await screen.findByText("Nothing here yet.");
    const before = calls.length;
    rerender(<Panel refreshKey={1} />);
    await waitFor(() => expect(calls.length).toBeGreaterThan(before));
    const afterTurn = calls.length;
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    await waitFor(() => expect(calls.length).toBeGreaterThan(afterTurn));
  });
});

describe("the workspace header", () => {
  it("shows the title and the goal, and saves an edit", async () => {
    const { calls } = viewer({
      "GET /api/v1/workspaces/options": OPTIONS,
      "PATCH /api/v1/workspaces/w1": ws({ title: "Solar 2" }),
    });
    const onChange = vi.fn();
    render(<WorkspaceHeader workspace={ws()} onChange={onChange} onItems={vi.fn()} />);
    expect(screen.getByRole("heading", { name: "Solar install" })).toBeTruthy();
    expect(screen.getByText("Pick an installer")).toBeTruthy();
    // A personal workspace carries no mark.
    expect(document.querySelector(".shared-mark")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    await screen.findByText("Tasks and projects");
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Solar 2" } });
    // The notes are a document, so the drawer links to it and holds no field.
    expect(screen.queryByLabelText("Notes")).toBeNull();
    expect(
      screen.getByRole("link", { name: "Workspace notes" }).getAttribute("href"),
    ).toBe("/documents/alex/ws-solar-notes");
    fireEvent.change(screen.getByLabelText("Messages to your phone"), {
      target: { value: "questions" },
    });
    fireEvent.click(screen.getByLabelText(/github/));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({
      title: "Solar 2",
      goal: "Pick an installer",
      model: "",
      notify: "questions",
      agent: "",
      servers: ["tasks", "github"],
    });
  });

  it("changes the agent in the settings", async () => {
    const { calls } = viewer({
      "GET /api/v1/workspaces/options": OPTIONS,
      "PATCH /api/v1/workspaces/w1": ws({ agent: "coach" }),
    });
    const onChange = vi.fn();
    render(<WorkspaceHeader workspace={ws({ agent: "ste" })} onChange={onChange} onItems={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const field = (await screen.findByLabelText("Agent")) as HTMLSelectElement;
    // The drawer shows the agent the workspace holds.
    expect(field.value).toBe("ste");
    fireEvent.change(field, { target: { value: "coach" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(calls.find((c) => c.method === "PATCH")?.body).toMatchObject({ agent: "coach" });
  });

  it("keeps an agent the library no longer holds", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    render(<WorkspaceHeader workspace={ws({ agent: "gone" })} onChange={vi.fn()} onItems={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const field = (await screen.findByLabelText("Agent")) as HTMLSelectElement;
    expect(field.value).toBe("gone");
    expect([...field.options].map((o) => o.value)).toEqual(["", "coach", "ste", "gone"]);
  });

  it("says which template a workspace was made from, and nothing for one made by hand", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    const { unmount } = render(
      <WorkspaceHeader
        workspace={ws({ template: "Code review" })}
        onChange={vi.fn()}
        onItems={vi.fn()}
      />,
    );
    expect(screen.getByText("Made from Code review")).toBeDefined();
    unmount();

    render(<WorkspaceHeader workspace={ws()} onChange={vi.fn()} onItems={vi.fn()} />);
    expect(screen.queryByText(/Made from/)).toBeNull();
  });

  it("pauses, resumes and archives with a status change", async () => {
    const { calls } = viewer({
      "GET /api/v1/workspaces/options": OPTIONS,
      "PATCH /api/v1/workspaces/w1": ws({ status: "paused" }),
    });
    render(<WorkspaceHeader workspace={ws()} onChange={vi.fn()} onItems={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ status: "paused" });
  });

  it("marks a shared workspace with the two-person icon beside the title", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    const shared = ws({ slug: "thanksgiving", title: "Thanksgiving", owner: "alex", shared: true, members: ["mia"] });
    render(
      <SessionContext.Provider value={session("alex", "Alex")}>
        <WorkspaceHeader workspace={shared} onChange={vi.fn()} onItems={vi.fn()} />
      </SessionContext.Provider>,
    );
    const heading = screen.getByRole("heading");
    expect(heading.querySelector(".shared-mark svg.j-icon")).not.toBeNull();
    // The icon stands for no text: the title is the name alone.
    expect(heading.textContent).toBe("Thanksgiving");
  });

  it("carries the charm beside the title, next to the shared mark", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    const shared = ws({
      slug: "thanksgiving",
      title: "Thanksgiving",
      owner: "alex",
      shared: true,
      members: ["mia"],
      charm: { state: "working", reason: "assignment 31 is running" },
    });
    const working = render(
      <SessionContext.Provider value={session("alex", "Alex")}>
        <WorkspaceHeader workspace={shared} onChange={vi.fn()} onItems={vi.fn()} />
      </SessionContext.Provider>,
    );
    let heading = screen.getByRole("heading");
    expect(heading.querySelector(".shared-mark svg.j-icon")).not.toBeNull();
    expect(heading.querySelector(".work-charm.working")?.getAttribute("title")).toBe(
      "assignment 31 is running",
    );
    expect(heading.textContent).toBe("Thanksgiving");
    working.unmount();

    // A workspace with nothing in flight and nothing waiting carries none.
    render(<WorkspaceHeader workspace={ws()} onChange={vi.fn()} onItems={vi.fn()} />);
    heading = screen.getByRole("heading");
    expect(heading.querySelector(".work-charm")).toBeNull();
  });

  it("names the people of a shared workspace under the title, and not in the drawer", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    const shared = ws({ slug: "thanksgiving", title: "Thanksgiving", owner: "alex", shared: true, members: ["mia"] });
    render(
      <SessionContext.Provider value={session("alex", "Alex")}>
        <WorkspaceHeader workspace={shared} onChange={vi.fn()} onItems={vi.fn()} />
      </SessionContext.Provider>,
    );
    expect((await screen.findByText("Alex, Mia")).className).toContain("subtitle");
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    await screen.findByText("Tasks and projects");
    // The people never change, so the drawer has no field for them.
    expect(within(document.querySelector(".ws-dialog") as HTMLElement).queryByText("People")).toBeNull();
  });

  it("changes a shared workspace by its id, never by its slug ref", async () => {
    const shared = ws({ id: "s4", slug: "thanksgiving", title: "Thanksgiving", owner: "alex", shared: true, members: ["mia"] });
    const { calls } = viewer({
      "GET /api/v1/workspaces/options": OPTIONS,
      "PATCH /api/v1/workspaces/s4": shared,
    });
    render(<WorkspaceHeader workspace={shared} onChange={vi.fn()} onItems={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    expect(calls.find((c) => c.method === "PATCH")?.path).toBe("/api/v1/workspaces/s4");
  });

  it("sets the notify mode of the signed-in person in a shared workspace", async () => {
    const shared = ws({ id: "s4", slug: "thanksgiving", title: "Thanksgiving", owner: "alex", shared: true, members: ["mia"] });
    const { calls } = viewer({
      "GET /api/v1/workspaces/options": OPTIONS,
      "GET /api/v1/workspaces/s4/notify": { mode: "decide", default: "decide" },
      "POST /api/v1/workspaces/s4/notify": { mode: "all", default: "decide" },
    });
    render(<WorkspaceHeader workspace={shared} onChange={vi.fn()} onItems={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const field = (await screen.findByLabelText("When Joshua may reach you here")) as HTMLSelectElement;
    expect(field.value).toBe("decide");
    fireEvent.change(field, { target: { value: "all" } });
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    const post = calls.find((c) => c.method === "POST");
    expect(post?.path).toBe("/api/v1/workspaces/s4/notify");
    expect(post?.body).toEqual({ mode: "all" });
  });

  it("has no notify mode in a personal workspace, where nobody else writes", async () => {
    const { calls } = viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    render(<WorkspaceHeader workspace={ws()} onChange={vi.fn()} onItems={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    await screen.findByText("Tasks and projects");
    expect(screen.queryByLabelText("When Joshua may reach you here")).toBeNull();
    expect(calls.some((c) => c.path.endsWith("/notify"))).toBe(false);
  });

  it("points at the Profile page for the device, and holds no control of its own", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    render(<WorkspaceHeader workspace={ws()} onChange={vi.fn()} onItems={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    await screen.findByText("Tasks and projects");
    // The subscription is one person's and one device's, so the drawer says
    // where it lives and offers nothing of its own.
    expect(screen.getByRole("link", { name: "Profile page" }).getAttribute("href")).toEqual("/me");
    expect(screen.queryByRole("button", { name: "Turn on notifications" })).toBeNull();
  });

  it("offers Resume for a paused workspace", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    render(<WorkspaceHeader workspace={ws({ status: "paused" })} onChange={vi.fn()} onItems={vi.fn()} />);
    expect(screen.getByText("paused")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect(await screen.findByRole("button", { name: "Resume" })).toBeTruthy();
  });
});

describe("the routes", () => {
  it("reserves w and new, so neither address is the chat of a person", () => {
    expect(validPerson("w")).toBe(false);
    expect(validPerson("wendy")).toBe(true);
    expect(validPerson("new")).toBe(false);
    expect(validPerson("newton")).toBe(true);
  });

  it("opens a workspace at /chat/w/:space/:slug with its chat on the workspace", async () => {
    const { calls } = viewer({
      "GET /api/v1/session": { person: { id: "alex", name: "Alex", role: "member" }, sections: [] },
      "GET /api/v1/workspaces/alex%2Fsolar": ws(),
      "GET /api/v1/workspaces": { workspaces: [ws()] },
      "GET /api/v1/workspaces/w1/items": { items: [item()] },
      "GET /api/v1/chat/alex/history": { messages: [], nextBefore: null },
    });
    render(
      <MemoryRouter initialEntries={["/chat/w/alex/solar"]}>
        <Routes>
          <Route path="/chat/w/:space/:slug" element={<WorkspacePage />} />
          <Route path="/chat/:person" element={<ChatPage />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "Solar install" })).toBeTruthy();
    await screen.findByText("Quote");
    const history = calls.find((c) => c.path === "/api/v1/chat/alex/history");
    expect(history).toBeTruthy();
    // The history call names the workspace by its id, never by its slug ref.
    const asked = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls
      .map(([u]) => String(u))
      .find((u) => u.includes("/history"));
    expect(asked).toContain("workspace=w1");
    expect(asked).not.toContain("solar");
  });

  it("fits the shell to the visible viewport in a workspace too", async () => {
    viewer({
      "GET /api/v1/session": { person: { id: "alex", name: "Alex", role: "member" }, sections: [] },
      "GET /api/v1/workspaces/alex%2Fsolar": ws(),
      "GET /api/v1/workspaces": { workspaces: [ws()] },
      "GET /api/v1/workspaces/w1/items": { items: [] },
      "GET /api/v1/chat/alex/history": { messages: [], nextBefore: null },
    });
    // The visual viewport of a phone, which the software keyboard shrinks
    // while the layout keeps its height (viewport.ts).
    const vv = Object.assign(new EventTarget(), { height: window.innerHeight, offsetTop: 0 });
    vi.stubGlobal("visualViewport", vv);
    render(
      <MemoryRouter initialEntries={["/chat/w/alex/solar"]}>
        <Routes>
          <Route path="/chat/w/:space/:slug" element={<WorkspacePage />} />
        </Routes>
      </MemoryRouter>,
    );
    await screen.findByLabelText("Message to Joshua");
    const root = document.documentElement;
    expect(root.classList.contains("vv-fit")).toBe(true);
    act(() => {
      vv.height = 400;
      vv.dispatchEvent(new Event("resize"));
    });
    expect(root.style.getPropertyValue("--vvh")).toBe("400px");
    expect(root.classList.contains("kb-open")).toBe(true);
  });

  it("reads a shared thread as a group chat: own messages right, the others left and named", async () => {
    const row = (id: number, role: "person" | "joshua", text: string, who?: string) => ({
      id,
      role,
      text,
      status: "ok",
      at: "2026-01-01T10:00:00Z",
      ...(who ? { who } : {}),
    });
    viewer({
      "GET /api/v1/session": { person: { id: "mia", name: "Mia", role: "member" }, sections: [] },
      "GET /api/v1/workspaces/shared%2Fthanksgiving": ws({
        slug: "thanksgiving",
        title: "Thanksgiving",
        owner: "alex",
        shared: true,
        members: ["mia"],
      }),
      "GET /api/v1/workspaces": { workspaces: [] },
      "GET /api/v1/workspaces/w1/items": { items: [] },
      "GET /api/v1/chat/mia/history": {
        messages: [
          row(1, "person", "I'll bring pie", "Mia"),
          row(2, "person", "the oven is mine", "Alex"),
          row(3, "joshua", "Noted."),
        ],
        nextBefore: null,
      },
    });
    render(
      <MemoryRouter initialEntries={["/chat/w/shared/thanksgiving"]}>
        <Routes>
          <Route path="/chat/w/:space/:slug" element={<WorkspacePage />} />
        </Routes>
      </MemoryRouter>,
    );
    await screen.findByText("I'll bring pie");
    const mine = screen.getByText("I'll bring pie").closest("article");
    const other = screen.getByText("the oven is mine").closest("article");
    expect(mine?.className).toBe("msg msg-person");
    expect(other?.className).toBe("msg msg-person msg-other");
    expect(within(other as HTMLElement).getByText("Alex").className).toBe("msg-who");
    expect(mine?.querySelector(".msg-who")).toBeNull();
    // Each writer has a colour of their own.
    const tones = [mine, other].map((el) => el?.querySelector(".bubble")?.className);
    expect(tones[0]).not.toBe(tones[1]);
    // The answer is marked as Joshua's.
    const names = [...document.querySelectorAll(".msg-who")].map((el) => el.textContent);
    expect(names).toEqual(["Alex", "Joshua"]);
  });

  it("keeps the layout of a personal workspace: no name and no colour", async () => {
    viewer({
      "GET /api/v1/session": { person: { id: "alex", name: "Alex", role: "member" }, sections: [] },
      "GET /api/v1/workspaces/alex%2Fsolar": ws(),
      "GET /api/v1/workspaces": { workspaces: [ws()] },
      "GET /api/v1/workspaces/w1/items": { items: [] },
      "GET /api/v1/chat/alex/history": {
        messages: [
          { id: 1, role: "person", text: "How long?", status: "ok", at: "2026-01-01T10:00:00Z" },
          { id: 2, role: "joshua", text: "Eleven years.", status: "ok", at: "2026-01-01T10:00:01Z" },
        ],
        nextBefore: null,
      },
    });
    render(
      <MemoryRouter initialEntries={["/chat/w/alex/solar"]}>
        <Routes>
          <Route path="/chat/w/:space/:slug" element={<WorkspacePage />} />
        </Routes>
      </MemoryRouter>,
    );
    await screen.findByText("How long?");
    expect(screen.getByText("How long?").closest("article")?.className).toBe("msg msg-person");
    expect(screen.getByText("How long?").className).toBe("bubble");
    expect(document.querySelector(".msg-who")).toBeNull();
    expect(document.querySelector(".msg-other")).toBeNull();
  });

  it("marks the thread read up to the newest row on screen, and asks for the counts again", async () => {
    const thread = ws({
      slug: "thanksgiving",
      title: "Thanksgiving",
      owner: "alex",
      shared: true,
      members: ["mia"],
    });
    const { calls } = viewer({
      "GET /api/v1/session": { person: { id: "mia", name: "Mia", role: "member" }, sections: [] },
      "GET /api/v1/workspaces/shared%2Fthanksgiving": thread,
      "GET /api/v1/workspaces": { workspaces: [{ ...thread, unread: 2 }] },
      "GET /api/v1/workspaces/w1/items": { items: [] },
      "GET /api/v1/chat/mia/history": {
        messages: [
          { id: 7, role: "person", text: "the oven is mine", status: "ok", at: "2026-01-01T10:00:00Z", who: "Alex" },
          { id: 8, role: "joshua", text: "Noted.", status: "ok", at: "2026-01-01T10:00:01Z" },
        ],
        nextBefore: null,
      },
      "POST /api/v1/workspaces/w1/read": { last_read_turn_id: 8, unread: 0 },
    });
    render(
      <MemoryRouter initialEntries={["/chat/w/shared/thanksgiving"]}>
        <Routes>
          <Route path="/chat/w/:space/:slug" element={<WorkspacePage />} />
        </Routes>
      </MemoryRouter>,
    );
    await screen.findByText("Noted.");
    // The newest row of the thread, and that row alone, is the mark.
    await waitFor(() => {
      const read = calls.filter((c) => c.path.endsWith("/read"));
      expect(read.map((c) => c.body)).toEqual([{ turn_id: 8 }]);
    });
    // The list of the threads is loaded again, so the count beside the name is
    // the new one.
    await waitFor(() =>
      expect(calls.filter((c) => c.path === "/api/v1/workspaces").length).toBeGreaterThan(1),
    );
  });

  it("marks nothing in the normal chat: a count belongs to a workspace thread", async () => {
    const { calls } = viewer({
      "GET /api/v1/workspaces": { workspaces: [ws()] },
      "GET /api/v1/chat/alex/history": {
        messages: [{ id: 4, role: "joshua", text: "Eleven years.", status: "ok", at: "2026-01-01T10:00:00Z" }],
        nextBefore: null,
      },
    });
    render(
      <MemoryRouter initialEntries={["/chat/alex"]}>
        <Routes>
          <Route path="/chat/:person" element={<ChatPage />} />
        </Routes>
      </MemoryRouter>,
    );
    await screen.findByText("Eleven years.");
    expect(calls.some((c) => c.path.endsWith("/read"))).toBe(false);
  });

  it("sends a one-segment slug link to the permanent address of its workspace, its id", async () => {
    const shared = ws({ id: "s9", slug: "thanksgiving", title: "Thanksgiving", owner: "alex", shared: true, members: ["mia"] });
    viewer({
      "GET /api/v1/session": { person: { id: "mia", name: "Mia", role: "member" }, sections: [] },
      "GET /api/v1/workspaces/thanksgiving": shared,
      "GET /api/v1/workspaces/s9": shared,
      "GET /api/v1/workspaces": { workspaces: [shared] },
      "GET /api/v1/workspaces/s9/items": { items: [] },
      "GET /api/v1/chat/mia/history": { messages: [], nextBefore: null },
    });
    render(
      <MemoryRouter initialEntries={["/chat/w/thanksgiving"]}>
        <Where />
        <Routes>
          <Route path="/chat/w/:ref" element={<WorkspaceLink />} />
        </Routes>
      </MemoryRouter>,
    );
    // The id opens the workspace where it is: no slug a later workspace may
    // take stands in the address.
    expect(await screen.findByRole("heading", { name: /Thanksgiving/ })).toBeTruthy();
    expect(screen.getByTestId("where").textContent).toBe("/chat/w/s9");
  });

  // A tap in the list of the threads changes the ref of a screen that stays
  // mounted, so the
  // screen renders with the new ref while it still holds the workspace of the
  // one before. That workspace must never send the browser to its own
  // address, or the switch the person made is undone.
  it("switches from one workspace to another, and never goes back to the first", async () => {
    const solar = ws({ id: "a", slug: "solar", title: "Solar install" });
    const trip = ws({ id: "b", slug: "trip", title: "Trip" });
    viewer({
      "GET /api/v1/session": {
        person: { id: "alex", name: "Alex", role: "member" },
        sections: [{ key: "chat", label: "Chat", path: "/chat/alex" }],
      },
      "GET /api/v1/workspaces/a": solar,
      "GET /api/v1/workspaces/b": trip,
      "GET /api/v1/workspaces": { workspaces: [solar, trip] },
      "GET /api/v1/workspaces/a/items": { items: [item({ title: "The solar quote" })] },
      "GET /api/v1/workspaces/b/items": { items: [item({ id: "i2", title: "The trip quote" })] },
      "GET /api/v1/chat/alex/history": { messages: [], nextBefore: null },
      "GET /api/v1/chat/alex/held": { held: [] },
    });
    const seen: string[] = [];
    render(
      <MemoryRouter initialEntries={["/chat/w/a"]}>
        <Trail seen={seen} />
        <Routes>
          <Route path="/chat/w/:ref" element={<WorkspaceLink />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "Solar install" })).toBeTruthy();
    await screen.findByText("The solar quote");

    // The link of the other workspace in the sidebar, as a person taps it.
    fireEvent.click(await screen.findByRole("link", { name: "Trip", hidden: true }));
    expect(await screen.findByRole("heading", { name: "Trip" })).toBeTruthy();
    await screen.findByText("The trip quote");
    expect(screen.queryByRole("heading", { name: "Solar install" })).toBeNull();
    // The screen stays there: no address after the new one is the old one.
    expect(screen.getByTestId("where").textContent).toBe("/chat/w/b");
    expect(seen.slice(seen.indexOf("/chat/w/b"))).toEqual(["/chat/w/b"]);
  });

  // A closed workspace keeps its slug and frees its name, so two rows can
  // hold `test`. Opened by its id, the closed one must be the row every call
  // of the screen addresses: its thread, its items, its read mark, its notify
  // mode, and a change of it.
  it("names a workspace by its id, so a live workspace of the same slug is never touched", async () => {
    const closed = ws({
      id: "old",
      slug: "test",
      title: "Test",
      status: "archived",
      shared: true,
      members: ["mia"],
    });
    const live = ws({ id: "new", slug: "test", title: "Test" });
    const { calls } = viewer({
      "GET /api/v1/session": { person: { id: "alex", name: "Alex", role: "member" }, sections: [] },
      "GET /api/v1/workspaces/old": closed,
      "GET /api/v1/workspaces": { workspaces: [live] },
      "GET /api/v1/workspaces/options": OPTIONS,
      "GET /api/v1/workspaces/old/items": { items: [item({ title: "The closed quote" })] },
      "GET /api/v1/workspaces/old/notify": { mode: "decide", default: "decide" },
      "POST /api/v1/workspaces/old/read": { last_read_turn_id: 5, unread: 0 },
      "PATCH /api/v1/workspaces/old": closed,
      // The row that took the name answers with its own thread and items, so
      // a call that named the ref would show them.
      "GET /api/v1/workspaces/test": live,
      "GET /api/v1/workspaces/alex%2Ftest": live,
      "GET /api/v1/workspaces/new/items": { items: [item({ id: "i2", title: "The live quote" })] },
      "GET /api/v1/chat/alex/history": {
        messages: [{ id: 5, role: "joshua", text: "The closed thread.", status: "ok", at: "2026-01-01T10:00:00Z" }],
        nextBefore: null,
      },
      "GET /api/v1/chat/alex/held": { held: [] },
    });
    render(
      <MemoryRouter initialEntries={["/chat/w/old"]}>
        <Routes>
          <Route path="/chat/w/:ref" element={<WorkspaceLink />} />
        </Routes>
      </MemoryRouter>,
    );
    // The thread and the items of the closed row, and not of the live one.
    await screen.findByText("The closed thread.");
    await screen.findByText("The closed quote");
    expect(screen.queryByText("The live quote")).toBeNull();
    // The read mark names the closed row.
    await waitFor(() => expect(calls.some((c) => c.path === "/api/v1/workspaces/old/read")).toBe(true));
    // A turn goes to the closed thread, by its id.
    fireEvent.change(screen.getByLabelText("Message to Joshua"), { target: { value: "still here?" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(calls.some((c) => c.path.endsWith("/turns"))).toBe(true));
    expect(calls.find((c) => c.path.endsWith("/turns"))?.body).toEqual({
      text: "still here?",
      workspace: "old",
    });
    // So does a change from the header, and the notify mode of the person.
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.click(await screen.findByRole("button", { name: "Resume" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    expect(calls.some((c) => c.path === "/api/v1/workspaces/old/notify")).toBe(true);

    // No call of this screen names one workspace by its slug ref: the id, and
    // the list and the options, which name none.
    const named = calls.filter(
      (c) => c.path.startsWith("/api/v1/workspaces/") && c.path !== "/api/v1/workspaces/options",
    );
    expect(named.length).toBeGreaterThan(4);
    for (const call of named) {
      expect(call.path.startsWith("/api/v1/workspaces/old")).toBe(true);
    }
    // The chat calls name the id too, never the slug.
    const chat = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls
      .map(([u]) => String(u))
      .filter((u) => u.includes("/api/v1/chat/"));
    expect(chat.some((u) => u.includes("workspace=old"))).toBe(true);
    for (const url of chat) expect(url).not.toContain("test");
  });

  it("holds a message written while a turn of the workspace runs", async () => {
    const { calls } = viewer({
      "GET /api/v1/session": { person: { id: "alex", name: "Alex", role: "member" }, sections: [] },
      "GET /api/v1/workspaces/alex%2Fsolar": ws(),
      "GET /api/v1/workspaces": { workspaces: [ws()] },
      "GET /api/v1/workspaces/w1/items": { items: [item()] },
      "GET /api/v1/chat/alex/history": {
        messages: [],
        nextBefore: null,
        pending: { turnId: "t-1", state: "running", since: new Date().toISOString(), text: "earlier" },
      },
      "GET /api/v1/chat/alex/held": { held: [] },
      "POST /api/v1/chat/alex/held": { held: [{ id: "h1", text: "one more", at: "2026-01-01T10:00:00Z" }] },
    });
    render(
      <MemoryRouter initialEntries={["/chat/w/alex/solar"]}>
        <Routes>
          <Route path="/chat/w/:space/:slug" element={<WorkspacePage />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "Solar install" })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Message to Joshua"), { target: { value: "one more" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("Waiting to go as the next turn")).toBeTruthy();
    const add = calls.find((c) => c.method === "POST" && c.path === "/api/v1/chat/alex/held");
    expect(add?.body).toEqual({ text: "one more", workspace: "w1" });
    // The hold of the thread is asked for with the workspace, and no turn went out.
    const asked = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls
      .map(([u]) => String(u))
      .find((u) => u.includes("/held"));
    expect(asked).toBe("/api/v1/chat/alex/held?workspace=w1");
    expect(calls.some((c) => c.path.endsWith("/turns"))).toBe(false);
  });

  it("says so for a workspace that does not exist", async () => {
    viewer({ "GET /api/v1/session": { person: { id: "alex", name: "Alex", role: "member" }, sections: [] } });
    render(
      <MemoryRouter initialEntries={["/chat/w/alex/nope"]}>
        <Routes>
          <Route path="/chat/w/:space/:slug" element={<WorkspacePage />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByText("This workspace does not exist.")).toBeTruthy();
  });

  it("creates from the list of the threads and goes to the new workspace", async () => {
    viewer({
      "GET /api/v1/session": {
        person: { id: "alex", name: "Alex", role: "member" },
        sections: [{ key: "chat", label: "Chat", path: "/chat/alex" }],
      },
      "GET /api/v1/workspaces": { workspaces: [] },
      "GET /api/v1/workspaces/options": OPTIONS,
      "POST /api/v1/workspaces": ws({ id: "w7", slug: "trip", title: "Trip" }),
      "GET /api/v1/chat/alex/history": { messages: [], nextBefore: null },
    });
    render(
      <MemoryRouter initialEntries={["/chat/alex"]}>
        <Routes>
          <Route path="/chat/:person" element={<ChatPage />} />
          <Route path={NEW_WORKSPACE_PATH} element={<NewWorkspacePage />} />
          <Route path="/chat/w/:ref" element={<Where />} />
        </Routes>
      </MemoryRouter>,
    );
    // "+ New workspace" opens the page at its own address, and the chat screen
    // holds no form of its own.
    fireEvent.click(await screen.findByRole("link", { name: "+ New workspace" }));
    fireEvent.change(await screen.findByLabelText("Title"), { target: { value: "Trip" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    expect((await screen.findByTestId("where")).textContent).toBe("/chat/w/w7");
  });

  it("opens the new workspace page from the list of the threads", async () => {
    viewer({
      "GET /api/v1/session": {
        person: { id: "alex", name: "Alex", role: "member" },
        sections: [{ key: "chat", label: "Chat", path: "/chat/alex" }],
      },
      "GET /api/v1/workspaces": { workspaces: [] },
      "GET /api/v1/chat/alex/history": { messages: [], nextBefore: null },
    });
    render(
      <MemoryRouter initialEntries={["/chat/alex"]}>
        <Routes>
          <Route path="/chat/:person" element={<ChatPage />} />
          <Route path={NEW_WORKSPACE_PATH} element={<Where />} />
        </Routes>
      </MemoryRouter>,
    );
    const link = await screen.findByRole("link", { name: "+ New workspace" });
    expect(link.getAttribute("href")).toBe(NEW_WORKSPACE_PATH);
    fireEvent.click(link);
    expect((await screen.findByTestId("where")).textContent).toBe(NEW_WORKSPACE_PATH);
  });
});

describe("the dialogs on a phone", () => {
  it("has a growing goal field and a footer with the buttons outside the scrolling body", async () => {
    viewer({ "GET /api/v1/workspaces/options": OPTIONS });
    render(<WorkspaceHeader workspace={ws()} onChange={vi.fn()} onItems={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const goal = await screen.findByLabelText("Goal");
    expect(goal.tagName).toBe("TEXTAREA");
    expect(goal.className).toContain("grow");
    const body = document.querySelector(".ws-body") as HTMLElement;
    const footer = document.querySelector(".ws-actions") as HTMLElement;
    expect(body.contains(goal)).toBe(true);
    expect(body.contains(footer)).toBe(false);
    expect(footer.contains(screen.getByRole("button", { name: "Save" }))).toBe(true);
  });

  it("does not scroll a dialog when a box is ticked", () => {
    // A tick opens no keyboard, so nothing is brought into sight: the body of
    // the dialog keeps the place the person left it at.
    const intoView = vi.fn();
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      value: intoView,
      configurable: true,
      writable: true,
    });
    vi.useFakeTimers();
    try {
      const box = document.createElement("input");
      box.type = "checkbox";
      scrollFieldIntoView({ target: box });
      const field = document.createElement("input");
      field.type = "text";
      scrollFieldIntoView({ target: field });
      vi.runOnlyPendingTimers();
      expect(intoView).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });
});
