// The workspace calls: `/api/v1/workspaces`, which the viewer proxies to core.
//
// Every call that names one workspace names it by its id, and so do the chat
// turn and history calls. The id is the one name of a row: a closed workspace
// keeps its slug and frees its name, so a ref `<space>/<slug>` may move to
// another workspace, and a viewer that sent a ref would read and write the row
// that took the name. The ref is the human-readable form, for a person to read
// and for an address a person types; `linkOf` builds the address of the screen
// of a workspace, which is its id.

import { deleteJson, getJson, patchJson, postJson, type Running } from "./client";

export type WorkspaceStatus = "active" | "paused" | "archived";
export type Notify = "none" | "questions" | "questions+finishes";

export interface Workspace {
  id: string;
  slug: string;
  title: string;
  owner: string;
  goal: string;
  // The notes of the workspace: the body of its notes document, which is also
  // its first item, pinned. `notes_url` is the page of the viewer that opens
  // that document, where a person comments on a line of the notes.
  notes: string;
  notes_url: string;
  servers: string[];
  model: string | null;
  notify: Notify;
  // The agent of the workspace: the slug of an agent of the library
  // (`wiki/agents/<slug>.md`, kind `workspace`), or "" for none. It sets how
  // Joshua writes here and which servers the thread may call.
  agent: string;
  status: WorkspaceStatus;
  // The name of the template this workspace was made from, or "" for one made
  // by hand. The workspace holds a copy of that setup, so a later change of
  // the template leaves it as it is.
  template?: string;
  // A shared workspace is one thread that several people write in. `members`
  // holds the ids beside the owner, and they never change after the create.
  shared: boolean;
  members: string[];
  // How many rows of the thread the signed-in person has not read. Only the
  // list gives it, and it is the count of that person alone: in a shared
  // workspace every other person has one of their own.
  unread?: number;
  // When the workspace row was last edited, as core stamps it.
  updated_at?: string;
  // When something last happened in the thread, as core stamps it: a message
  // of any writer moves it. The list of the sidebar orders by it, newest
  // first (`byActivity`).
  last_activity_at?: string;
  // When the workspace was closed, as core stamps it. Null, or absent, while
  // it is not closed. The Profile page shows the day of it beside the title
  // (pages/Me.tsx).
  archived_at?: string | null;
  // Whether Joshua is working for this workspace, or something of it waits
  // for a person. Null, or absent, when neither is true. The viewer composes
  // it (`gateway/joshua_gateway/viewer_workspaces.py`); the list and the read
  // of one workspace give it.
  charm?: Charm | null;
  // The running charm of the workspace: a long job of it has started and has
  // not ended (core/joshua_core/workspace_jobs.py). Null, or absent, when
  // nothing of it runs. While it is there the name of the workspace carries
  // the charm and no unread count (shell/ChatList.tsx).
  running?: Running | null;
}

/** Joshua is working for the workspace, or it waits for a person. */
export type CharmState = "working" | "waiting";

/** The charm beside the name of a workspace, with its one line of why. */
export interface Charm {
  state: CharmState;
  reason: string;
}

/**
 * When Joshua may reach one person of a shared workspace, which governs the
 * `notify_user` tool: `off` never, `decide` when the thread needs them, `all`
 * on every message another person writes.
 */
export type NotifyMode = "off" | "decide" | "all";

/** The notify mode of the signed-in person, and the default of the workspace. */
export interface NotifyModeState {
  mode: NotifyMode;
  default: NotifyMode;
}

/** How far a person has read a thread, as the read call answers. */
export interface ReadMark {
  last_read_turn_id: number;
  unread: number;
}

export interface WorkspaceItem {
  id: string;
  kind: string;
  ref: string;
  title: string;
  url: string | null;
  added_by: string;
  pinned: boolean;
  seen: boolean;
  // When the item was added, as core stamps it. The panel orders by it,
  // newest first, under the pinned rows. A row with no stamp is oldest.
  added_at?: string;
}

export interface ServerOption {
  name: string;
  description: string;
}

/** One model a workspace may run on: the id it holds, the name a person reads. */
export interface ModelOption {
  id: string;
  name: string;
}

/**
 * One agent a workspace may run, with the line the picker shows. A member
 * writes an agent as a page of the wiki, under `agents/`.
 */
export interface AgentOption {
  slug: string;
  name: string;
  description: string;
}

/**
 * One person a workspace may be shared with. The caller is not in the list.
 * `servers` is the servers that person may use, so a dialog keeps the
 * pre-pick of a shared workspace to the servers everyone in it can use.
 */
export interface PersonOption {
  id: string;
  name: string;
  servers?: string[];
}

/**
 * What a person may pick: the servers they may use, the models, the agents of
 * the library, the people they may share a workspace with, and `default_servers`,
 * the servers a new workspace starts with. Core keeps `default_servers` to
 * the servers this person may use, so a server they cannot reach is never
 * pre-picked.
 */
export interface Options {
  servers: ServerOption[];
  models: ModelOption[];
  agents: AgentOption[];
  people: PersonOption[];
  default_servers?: string[];
}

/**
 * One workspace template: the whole setup of a new workspace, as an admin
 * wrote it. A person sees only the templates whose servers they may all use,
 * and the dialog fills its fields from the one they pick.
 *
 * `repositories` and `notes` may hold the placeholder `{person}`, which the
 * server fills in with the id of the person who makes the workspace, so the
 * dialog sends neither: the server applies them.
 */
export interface Template {
  name: string;
  description: string;
  agent: string;
  servers: string[];
  repositories: string[];
  notes: string;
  /** Null keeps the notify setting of the instance. */
  notify: Notify | null;
  title: string;
}

export interface NewWorkspace {
  title: string;
  goal?: string;
  model?: string;
  agent?: string;
  // When Joshua writes to the phone about this workspace. Absent keeps the
  // default of the instance; a template may fill it in.
  notify?: Notify;
  servers: string[];
  // The other people of a shared workspace. An empty list is a workspace of
  // the person alone.
  members?: string[];
  // The name of the template the person picked. The server applies it: it
  // checks the servers again, fills `{person}` in, and writes the
  // repositories and the notes.
  template?: string;
}

export type WorkspacePatch = Partial<
  Pick<
    Workspace,
    "title" | "goal" | "notes" | "servers" | "model" | "notify" | "agent" | "status"
  >
>;

/** The namespace of a shared workspace, in a ref and in an address. */
export const SHARED = "shared";

/**
 * Where a workspace lives in the viewer: `/chat/w/<id>`, its permanent
 * address. A closed workspace keeps its slug but frees the name, so a later
 * workspace may hold `/chat/w/<space>/<slug>`; the id never moves. A slug
 * address still opens the workspace and goes to the id (ChatPage.tsx).
 */
export const linkOf = (workspace: Workspace): string =>
  `/chat/w/${encodeURIComponent(workspace.id)}`;

/**
 * The page that makes a workspace: `/chat/new`, a full page of the viewer
 * (chat/NewWorkspacePage.tsx). "+ New workspace" in the list of the threads
 * opens it.
 */
export const NEW_WORKSPACE_PATH = "/chat/new";

/**
 * The other address of a workspace, `/chat/w/<space>/<slug>`, where `<space>`
 * is `shared` for a shared workspace and the owner for a personal one. The
 * screen of a workspace opens there too, so the list of the threads marks the
 * thread on screen by this address as well as by `linkOf`.
 */
export const refLinkOf = (workspace: Workspace): string =>
  `/chat/w/${encodeURIComponent(workspace.shared ? SHARED : workspace.owner)}/${encodeURIComponent(
    workspace.slug,
  )}`;

// The slug core gives a title (core: store/repo.py, `slugify`), so a dialog
// can show the address a workspace will take before it exists.
const SLUG_MAX = 48;
const RESERVED_SLUGS = ["options", "templates"];

export function slugOf(title: string): string {
  const trim = (text: string) => text.replace(/^-+|-+$/g, "");
  const slug =
    trim(trim(title.toLowerCase().replace(/[^a-z0-9]+/g, "-")).slice(0, SLUG_MAX)) || "workspace";
  return RESERVED_SLUGS.includes(slug) ? `${slug}-1` : slug;
}

const BASE = "/workspaces";
// One workspace, by its id. Core's route takes a ref, and an id is one of the
// forms it takes; the id holds no slash, and goes encoded all the same.
const at = (id: string) => `${BASE}/${encodeURIComponent(id)}`;

export async function listWorkspaces(): Promise<Workspace[]> {
  const body = await getJson<{ workspaces?: Workspace[] }>(BASE);
  return Array.isArray(body.workspaces) ? body.workspaces : [];
}

/**
 * When something last happened in a workspace, as a number: the activity of
 * its thread, and the last edit of the row for an answer that carries no
 * activity stamp. A row with neither is oldest.
 */
const movedAt = (workspace: Workspace): number => {
  const when = Date.parse(workspace.last_activity_at ?? workspace.updated_at ?? "");
  return Number.isNaN(when) ? 0 : when;
};

/**
 * The rows of `workspaces`, newest activity first.
 *
 * The sort is stable, so rows that carry the same stamp, and rows that carry
 * none, keep the order the list gave them.
 */
export const byActivity = (workspaces: Workspace[]): Workspace[] =>
  [...workspaces].sort((a, b) => movedAt(b) - movedAt(a));

/**
 * One workspace, by its id. The screen resolves the address it was opened at
 * once, here, and every call after it takes `workspace.id`; so this is also
 * where a ref a person typed (`<space>/<slug>`, or a bare slug) is resolved,
 * and the screen then goes to the id (ChatPage.tsx).
 */
export const getWorkspace = (id: string) => getJson<Workspace>(at(id));
export const createWorkspace = (body: NewWorkspace) => postJson<Workspace>(BASE, body);
export const changeWorkspace = (id: string, body: WorkspacePatch) =>
  patchJson<Workspace>(at(id), body);
export const getOptions = () => getJson<Options>(`${BASE}/options`);

/**
 * The templates this person may use, in the order the server gives them. A
 * template whose servers they may not all use is not in the list.
 */
export async function listTemplates(): Promise<Template[]> {
  const body = await getJson<{ templates?: Template[] }>(`${BASE}/templates`);
  return Array.isArray(body.templates) ? body.templates : [];
}

/**
 * Mark the thread of a workspace read up to a row id, for the signed-in
 * person. The mark is theirs alone: in a shared workspace every other person
 * keeps the count they have.
 */
export const markRead = (id: string, turnId: number) =>
  postJson<ReadMark>(`${at(id)}/read`, { turn_id: turnId });

/**
 * The notify mode of the signed-in person in a workspace, and the write of it.
 * The mode is theirs alone: nobody sets the mode of another person.
 */
export const getNotifyMode = (id: string) => getJson<NotifyModeState>(`${at(id)}/notify`);
export const setNotifyMode = (id: string, mode: NotifyMode) =>
  postJson<NotifyModeState>(`${at(id)}/notify`, { mode });

export async function listItems(id: string): Promise<WorkspaceItem[]> {
  const body = await getJson<{ items?: WorkspaceItem[] }>(`${at(id)}/items`);
  return Array.isArray(body.items) ? body.items : [];
}

export const addItem = (
  id: string,
  item: { kind: string; ref: string; title?: string; url?: string },
) => postJson<WorkspaceItem>(`${at(id)}/items`, item);
export const pinItem = (id: string, itemId: string, pinned: boolean) =>
  patchJson<WorkspaceItem>(`${at(id)}/items/${encodeURIComponent(itemId)}`, { pinned });
export const removeItem = (id: string, itemId: string) =>
  deleteJson<unknown>(`${at(id)}/items/${encodeURIComponent(itemId)}`);
