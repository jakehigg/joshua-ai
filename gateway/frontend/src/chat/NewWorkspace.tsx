// The new workspace dialog: the template, the title, the goal, the model, the
// agent, the servers, and whether the workspace is shared.
// "Start from a template" stands above the fields and lists the templates this
// person may use: an admin writes them (Admin → Templates), and a person sees
// only the ones whose servers they may all use. "No template" is the first
// entry and gives the plain dialog. A pick fills in the title, the agent, the
// servers and the notify setting, and the person may change each one before
// they create the workspace. The repositories and the start notes of a
// template stay on the server: the create applies them and fills in the
// placeholder `{person}`.
// The agent sets how Joshua writes here, and
// an agent that names tools keeps the thread to those servers, inside the ones
// each person of the workspace may use. The servers start at the
// default set of the instance, which the owner writes as
// `workspaces.default_servers` and the options route keeps to the servers this
// person may use; a tick or an untick in the dialog wins from then on. For a
// shared workspace the pre-pick is kept to the servers that every person of
// the roster may use, which is the rule the create applies.
// Shared shows the other people of the roster: the ones
// ticked write in the one thread of the workspace, which then lives at
// `/chat/w/shared/<slug>`, one address for everyone. That slug is taken from
// the title and is one for the whole instance, so a title whose slug is taken
// is refused (409) and the dialog asks for another one. The people are set
// here and never change. The dialog creates the workspace and hands it to
// onCreated, which opens it. On a phone it is a
// full-height sheet: the fields scroll in `ws-body`, and Cancel and Create
// stay in a footer above the keyboard (index.css).

import { useEffect, useState, type FormEvent } from "react";
import { ApiError, errorText } from "../api/client";
import {
  createWorkspace,
  getOptions,
  listTemplates,
  SHARED,
  slugOf,
  type Notify,
  type Options,
  type Template,
  type Workspace,
} from "../api/workspaces";
import { GrowTextarea, scrollFieldIntoView } from "./GrowTextarea";
import { ServerChecklist } from "./ServerChecklist";
import { NOTIFY } from "./WorkspaceHeader";

/** The first entry of the template list: the plain dialog. */
export const NO_TEMPLATE = "No template";

export function NewWorkspace({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (workspace: Workspace) => void;
}) {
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

  useEffect(() => {
    let live = true;
    getOptions()
      .then((o) => live && setOptions(o))
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : "no options"));
    // A template list that does not load is no template list: the dialog then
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
      .then(onCreated)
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
    <div className="ws-overlay">
      <form className="ws-dialog" role="dialog" aria-modal="true" aria-label="New workspace" onSubmit={submit} onFocus={scrollFieldIntoView}>
        <h2>New workspace</h2>
        <div className="ws-body">
        {templates.length > 0 && (
          <fieldset className="ws-servers">
            <legend className="j-field-label">Start from a template</legend>
            <label className="ws-server">
              <input
                type="radio"
                name="ws-template"
                checked={template === ""}
                onChange={() => pickTemplate("")}
              />
              <span>
                <strong>{NO_TEMPLATE}</strong>
              </span>
            </label>
            {templates.map((t) => (
              <label key={t.name} className="ws-server">
                <input
                  type="radio"
                  name="ws-template"
                  checked={template === t.name}
                  onChange={() => pickTemplate(t.name)}
                />
                <span>
                  <strong>{t.name}</strong>
                  {t.description !== "" && <span className="j-meta"> {t.description}</span>}
                </span>
              </label>
            ))}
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
        <label className="ws-person">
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
          <fieldset className="ws-people">
            <legend className="j-field-label">People</legend>
            {(options?.people ?? []).length === 0 && (
              <p className="j-meta">Nobody else to share this with.</p>
            )}
            {(options?.people ?? []).map((person) => (
              <label key={person.id} className="ws-person">
                <input
                  type="checkbox"
                  checked={members.includes(person.id)}
                  onChange={() => toggleMember(person.id)}
                />
                <span>{person.name}</span>
              </label>
            ))}
            <p className="ws-link j-meta">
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
        </div>
        <div className="ws-actions">
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="send" disabled={!ready}>
            Create
          </button>
        </div>
      </form>
    </div>
  );
}
