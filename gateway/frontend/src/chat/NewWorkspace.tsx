// The new workspace dialog: title, goal, model, the agent, the servers, and
// whether the workspace is shared. The agent sets how Joshua writes here, and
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
  SHARED,
  slugOf,
  type Options,
  type Workspace,
} from "../api/workspaces";
import { GrowTextarea, scrollFieldIntoView } from "./GrowTextarea";
import { ServerChecklist } from "./ServerChecklist";

export function NewWorkspace({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (workspace: Workspace) => void;
}) {
  const [options, setOptions] = useState<Options | null>(null);
  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [model, setModel] = useState("");
  const [agent, setAgent] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  // Whether the person has touched the checklist. Until they do, the servers
  // follow the pre-pick, which the roster of a shared workspace narrows.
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
    return () => {
      live = false;
    };
  }, []);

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
      servers: picked,
      ...(shared ? { members } : {}),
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
