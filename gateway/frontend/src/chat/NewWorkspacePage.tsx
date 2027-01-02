// The new workspace page at `/chat/new`: the template, the title, the goal,
// the model, the agent, the servers, and whether the workspace is shared.
// "+ New workspace" in the list of the threads opens it (shell/ChatList.tsx).
//
// It is a full page of the viewer, with the app bar of every page, the crumbs
// "Chat / New workspace", and a footer that holds Cancel and Create. The page
// scrolls, and the footer stays at the bottom of the screen, so the two
// buttons are always in sight. Cancel goes back to the page the person came
// from, which the link carries in the state of the address.
//
// "Start from a template" stands above the fields and lists the templates this
// person may use: an admin writes them (Admin → Templates), and a person sees
// only the ones whose servers they may all use. Each template is one row, with
// the name on the first line and what it is for under it; the whole row is the
// click target and the picked row is highlighted. "No template" is the first
// row and is picked at the start, which gives the plain form. A pick fills in
// the title, the agent, the servers and the notify setting, and the person may
// change each one before they create the workspace. The repositories and the
// start notes of a template stay on the server: the create applies them and
// fills in the placeholder `{person}`.
//
// The agent sets how Joshua writes here, and an agent that names tools keeps
// the thread to those servers, inside the ones each person of the workspace
// may use. The servers are a compact grid of boxes. They start at the default
// set of the instance, which the owner writes as `workspaces.default_servers`
// and the options route keeps to the servers this person may use; a tick or an
// untick on the page wins from then on. For a shared workspace the pre-pick is
// kept to the servers that every person of the roster may use, which is the
// rule the create applies.
//
// Shared shows the other people of the roster: the ones ticked write in the one
// thread of the workspace, which then lives at `/chat/w/shared/<slug>`, one
// address for everyone. That slug is taken from the title and is one for the
// whole instance, so a title whose slug is taken is refused (409) and the page
// asks for another one. The people are set here and never change. The page
// creates the workspace and opens it.
//
// A tick on a box moves nothing. This page has no focus handler that scrolls:
// only a dialog on a phone brings the text field that has the focus into
// sight, and a box is no text field (GrowTextarea.tsx).

import { useEffect, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router";
import { ApiError, errorText } from "../api/client";
import {
  createWorkspace,
  getOptions,
  linkOf,
  listTemplates,
  SHARED,
  slugOf,
  type Notify,
  type Options,
  type Template,
} from "../api/workspaces";
import Shell, { useSession } from "../shell/Shell";
import { GrowTextarea } from "./GrowTextarea";
import { ServerChecklist } from "./ServerChecklist";
import { useWorkspaces } from "./useWorkspaces";
import { NOTIFY } from "./WorkspaceHeader";

/** The first row of the template list: the plain form. */
export const NO_TEMPLATE = "No template";

/** One row of the template list. The whole row is the click target. */
function TemplateRow({
  name,
  description,
  picked,
  onPick,
}: {
  name: string;
  description: string;
  picked: boolean;
  onPick: () => void;
}) {
  return (
    <label className={picked ? "v-ws-pick picked" : "v-ws-pick"}>
      <input type="radio" name="ws-template" checked={picked} onChange={onPick} />
      <span className="v-ws-pick-text">
        <strong>{name}</strong>
        {description !== "" && <span className="j-list-sub">{description}</span>}
      </span>
    </label>
  );
}

export function NewWorkspacePage() {
  const navigate = useNavigate();
  const { state } = useLocation();
  const { session } = useSession();
  const workspaces = useWorkspaces();
  const [options, setOptions] = useState<Options | null>(null);
  const [templates, setTemplates] = useState<Template[]>([]);
  // The name of the template the person picked, or "" for none.
  const [template, setTemplate] = useState("");
  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [model, setModel] = useState("");
  const [agent, setAgent] = useState("");
  const [notify, setNotify] = useState<Notify | null>(null);
  const [picked, setPicked] = useState<string[]>([]);
  // Whether the person has touched the checklist. Until they do, the servers
  // follow the pre-pick, which the roster of a shared workspace narrows. A
  // template fills the list, so picking one counts as their own pick.
  const [ownPick, setOwnPick] = useState(false);
  const [shared, setShared] = useState(false);
  const [members, setMembers] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  // The chat of the person, for the crumb and for Cancel with no page behind
  // it. Until the session is there, the picker at /chat is that address.
  const chat = session?.chat_url ?? "/chat";
  // Where Cancel goes: the address the link carries, when it is an address of
  // this app and not another site.
  const from = (state as { from?: unknown } | null)?.from;
  const inApp = typeof from === "string" && from.startsWith("/") && !from.startsWith("//");
  const back = inApp ? (from as string) : chat;

  useEffect(() => {
    document.title = "new workspace";
  }, []);

  useEffect(() => {
    let live = true;
    getOptions()
      .then((o) => live && setOptions(o))
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : "no options"));
    // A template list that does not load is no template list: the page then
    // works as it did before templates, and says nothing of its own.
    listTemplates()
      .then((list) => live && setTemplates(list))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);

  // The pick of a template fills each field it holds. The person may change
  // any of them after: nothing here locks a field.
  const pickTemplate = (name: string) => {
    setTemplate(name);
    const found = templates.find((t) => t.name === name);
    if (found === undefined) {
      setOwnPick(false);
      setNotify(null);
      return;
    }
    if (found.title !== "") setTitle(found.title);
    setAgent(found.agent);
    setNotify(found.notify);
    setPicked(found.servers);
    setOwnPick(true);
  };

  // The pre-pick: the default servers of the instance, kept to the ones every
  // other person of a shared workspace may use. A person who has ticked a
  // server of their own keeps their list, and this stops.
  useEffect(() => {
    if (options === null || ownPick) return;
    const reach = (id: string) => options.people.find((p) => p.id === id)?.servers ?? null;
    const everyone = shared ? members.map(reach) : [];
    setPicked(
      (options.default_servers ?? []).filter((name) =>
        everyone.every((servers) => servers === null || servers.includes(name)),
      ),
    );
  }, [options, ownPick, shared, members]);

  const slug = slugOf(title.trim());
  // A shared workspace with nobody in it is a workspace of one person, so
  // Create waits for at least one.
  const ready = title.trim() !== "" && !busy && (!shared || members.length > 0);
  const toggleMember = (id: string) =>
    setMembers(members.includes(id) ? members.filter((m) => m !== id) : [...members, id]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!ready) return;
    setBusy(true);
    setError("");
    createWorkspace({
      title: title.trim(),
      ...(goal.trim() ? { goal: goal.trim() } : {}),
      ...(model ? { model } : {}),
      ...(agent ? { agent } : {}),
      ...(notify ? { notify } : {}),
      servers: picked,
      ...(shared ? { members } : {}),
      ...(template ? { template } : {}),
    })
      .then((created) => {
        workspaces.reload();
        navigate(linkOf(created));
      })
      .catch((err: unknown) => {
        setBusy(false);
        setError(
          err instanceof ApiError && err.status === 409
            ? `A shared workspace called ${slug} exists. Pick another title.`
            : errorText(err, "the workspace was not created"),
        );
      });
  };

  return (
    <Shell section="chat" fill={false}>
      <nav className="j-crumbs">
        <Link to={chat}>Chat</Link> <span aria-hidden="true">/</span> <span>New workspace</span>
      </nav>
      <h1 className="j-doc-title">New workspace</h1>
      <form className="v-ws-new" aria-label="New workspace" onSubmit={submit}>
        {templates.length > 0 && (
          <fieldset>
            <legend className="j-field-label">Start from a template</legend>
            <div className="v-ws-grid">
              <TemplateRow
                name={NO_TEMPLATE}
                description="Fill in each field yourself."
                picked={template === ""}
                onPick={() => pickTemplate("")}
              />
              {templates.map((t) => (
                <TemplateRow
                  key={t.name}
                  name={t.name}
                  description={t.description}
                  picked={template === t.name}
                  onPick={() => pickTemplate(t.name)}
                />
              ))}
            </div>
          </fieldset>
        )}
        <label className="j-field-label" htmlFor="ws-title">
          Title
        </label>
        <input id="ws-title" value={title} onChange={(e) => setTitle(e.target.value)} autoFocus />
        <label className="j-field-label" htmlFor="ws-goal">
          Goal (optional)
        </label>
        <GrowTextarea id="ws-goal" rows={3} value={goal} onChange={(e) => setGoal(e.target.value)} />
        <label className="j-field-label" htmlFor="ws-model">
          Model
        </label>
        <select id="ws-model" value={model} onChange={(e) => setModel(e.target.value)}>
          <option value="">Default</option>
          {(options?.models ?? []).map((m) => (
            <option key={m.id} value={m.id}>
              {m.name}
            </option>
          ))}
        </select>
        <label className="j-field-label" htmlFor="ws-agent">
          Agent
        </label>
        <select id="ws-agent" value={agent} onChange={(e) => setAgent(e.target.value)}>
          <option value="">No agent</option>
          {(options?.agents ?? []).map((a) => (
            <option key={a.slug} value={a.slug}>
              {a.name}
            </option>
          ))}
        </select>
        {notify !== null && (
          <>
            <label className="j-field-label" htmlFor="ws-notify">
              Messages to your phone
            </label>
            <select
              id="ws-notify"
              value={notify}
              onChange={(e) => setNotify(e.target.value as Notify)}
            >
              {NOTIFY.map(([value, text]) => (
                <option key={value} value={value}>
                  {text}
                </option>
              ))}
            </select>
          </>
        )}
        <label className="v-ws-check">
          <input
            type="checkbox"
            checked={shared}
            onChange={(e) => {
              setShared(e.target.checked);
              if (!e.target.checked) setMembers([]);
            }}
          />
          <span>Shared</span>
        </label>
        {shared && (
          <fieldset>
            <legend className="j-field-label">People</legend>
            {(options?.people ?? []).length === 0 && (
              <p className="j-list-sub">Nobody else to share this with.</p>
            )}
            <div className="v-ws-grid">
              {(options?.people ?? []).map((person) => (
                <label key={person.id} className="v-ws-check">
                  <input
                    type="checkbox"
                    checked={members.includes(person.id)}
                    onChange={() => toggleMember(person.id)}
                  />
                  <span>{person.name}</span>
                </label>
              ))}
            </div>
            <p className="j-list-sub">
              Everyone in it writes in one thread, at /chat/w/{SHARED}/{slug}
            </p>
          </fieldset>
        )}
        <ServerChecklist
          servers={options?.servers ?? []}
          picked={picked}
          onChange={(next) => {
            setOwnPick(true);
            setPicked(next);
          }}
        />
        {error && (
          <p className="j-error" role="alert">
            {error}
          </p>
        )}
        <div className="v-ws-actions">
          <button type="button" className="j-btn ghost" onClick={() => navigate(back)}>
            Cancel
          </button>
          <button type="submit" className="j-btn primary" disabled={!ready}>
            Create
          </button>
        </div>
      </form>
    </Shell>
  );
}
