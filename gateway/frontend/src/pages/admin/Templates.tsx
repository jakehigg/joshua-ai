import { Fragment, useEffect, useState, type FormEvent, type ReactNode } from "react";

import { ApiError, getJson, postJson } from "../../api/client";
import type { Notify } from "../../api/workspaces";
import Empty from "../../ui/Empty";
import ErrorLine from "../../ui/ErrorLine";
import Spinner from "../../ui/Spinner";

/** One workspace template of `GET /api/v1/admin/templates`. */
export interface AdminTemplate {
  name: string;
  description: string;
  /** The slug of an agent of the library, or "" for none. */
  agent: string;
  servers: string[];
  repositories: string[];
  notes: string;
  /** Null keeps the notify setting of the instance. */
  notify: Notify | null;
  title: string;
  /** How many workspaces were made from this template. */
  workspaces: number;
}

/** One MCP server of the instance, as the editor offers it. */
export interface TemplateServer {
  name: string;
  description: string;
  /** Whether a person outside the admins may use it. */
  usable: boolean;
}

/** One agent a template may pick. */
export interface TemplateAgent {
  slug: string;
  name: string;
  description: string;
}

/** The answer of `GET /api/v1/admin/templates`. */
export interface AdminTemplates {
  templates: AdminTemplate[];
  servers: TemplateServer[];
  agents: TemplateAgent[];
}

/** What Joshua writes to the phone about a workspace, in the order shown. */
const NOTIFY: [string, string][] = [
  ["", "The default of the instance"],
  ["none", "Never"],
  ["questions", "Questions"],
  ["questions+finishes", "Questions and finishes"],
];

/** The placeholder a repository and the notes may hold. */
export const PLACEHOLDER = "{person}";

/** The line the editor shows for a server no member may use. */
export function warningOf(servers: string[], known: TemplateServer[]): string {
  const reach = new Map(known.map((server) => [server.name, server.usable]));
  const hidden = servers.filter((name) => reach.get(name) !== true);
  if (hidden.length === 0) {
    return "";
  }
  const word = hidden.length === 1 ? "server" : "servers";
  return (
    `No person outside the admins may use the ${word} ${hidden.join(", ")},` +
    " so they do not see this template. You can save it all the same."
  );
}

/** The addresses of a text field, one a line, with no empty line. */
export function linesOf(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line !== "");
}

/** An empty template: what the editor starts from for a new one. */
export function blank(): AdminTemplate {
  return {
    name: "",
    description: "",
    agent: "",
    servers: [],
    repositories: [],
    notes: "",
    notify: null,
    title: "",
    workspaces: 0,
  };
}

/**
 * The editor of one template: every field of the setup it holds.
 *
 * The server list is each MCP server of the instance, as a checkbox. A server
 * that no person outside the admins may use gets a warning, because a member
 * would not see the template at all; the save goes through all the same.
 */
function TemplateDialog({
  template,
  servers,
  agents,
  onClose,
  onSaved,
}: {
  template: AdminTemplate;
  servers: TemplateServer[];
  agents: TemplateAgent[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const fresh = template.name === "";
  const [name, setName] = useState<string>(template.name);
  const [description, setDescription] = useState<string>(template.description);
  const [title, setTitle] = useState<string>(template.title);
  const [agent, setAgent] = useState<string>(template.agent);
  const [notify, setNotify] = useState<string>(template.notify ?? "");
  const [picked, setPicked] = useState<string[]>(template.servers);
  const [repositories, setRepositories] = useState<string>(template.repositories.join("\n"));
  const [notes, setNotes] = useState<string>(template.notes);
  const [error, setError] = useState<string>("");
  const [busy, setBusy] = useState<boolean>(false);

  // Escape closes the dialog, as it closes every other one.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, [onClose]);

  // A server of the template that the instance no longer declares is still
  // shown, so the admin can untick it.
  const known = new Set(servers.map((server) => server.name));
  const shown: TemplateServer[] = [
    ...servers,
    ...picked
      .filter((name) => !known.has(name))
      .map((name) => ({ name, description: name, usable: false })),
  ];
  const warning = warningOf(picked, shown);
  const toggle = (server: string) =>
    setPicked(
      picked.includes(server) ? picked.filter((each) => each !== server) : [...picked, server],
    );

  async function submit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    setBusy(true);
    setError("");
    const body = {
      name: name.trim(),
      description: description.trim(),
      title: title.trim(),
      agent,
      notify: notify === "" ? null : notify,
      servers: picked,
      repositories: linesOf(repositories),
      notes,
    };
    const path = fresh ? "/admin/templates" : `/admin/templates/${encodeURIComponent(template.name)}`;
    try {
      await postJson<Record<string, unknown>>(path, body);
      onSaved();
      onClose();
    } catch (exc: unknown) {
      setBusy(false);
      setError(exc instanceof ApiError ? (exc.detail ?? exc.message) : "that template was not saved");
    }
  }

  return (
    <div className="v-admin-overlay">
      <form
        className="v-admin-dialog j-stack"
        role="dialog"
        aria-modal="true"
        aria-label={fresh ? "Add a template" : "Edit the template"}
        onSubmit={submit}
      >
        <h2 className="j-label">{fresh ? "add a template" : `edit ${template.name}`}</h2>
        <label className="j-field-label">
          its name
          <span className="j-field">
            <input
              name="name"
              value={name}
              placeholder="Code review"
              required
              onChange={(event) => setName(event.target.value)}
            />
          </span>
        </label>
        <label className="j-field-label">
          what it is for
          <span className="j-field">
            <input
              name="description"
              value={description}
              placeholder="One repository, the review agent, and the rules of the house."
              onChange={(event) => setDescription(event.target.value)}
            />
          </span>
        </label>
        <label className="j-field-label">
          the title of the workspace (optional)
          <span className="j-field">
            <input
              name="title"
              value={title}
              onChange={(event) => setTitle(event.target.value)}
            />
          </span>
        </label>
        <label className="j-field-label">
          its agent
          <select
            name="agent"
            value={agent}
            onChange={(event) => setAgent(event.target.value)}
          >
            <option value="">No agent</option>
            {agents.map((each) => (
              <option key={each.slug} value={each.slug}>
                {each.name}
              </option>
            ))}
          </select>
        </label>
        <label className="j-field-label">
          messages to the phone
          <select
            name="notify"
            value={notify}
            onChange={(event) => setNotify(event.target.value)}
          >
            {NOTIFY.map(([value, text]) => (
              <option key={value} value={value}>
                {text}
              </option>
            ))}
          </select>
        </label>
        <fieldset className="v-setting">
          <legend className="j-field-label">its servers</legend>
          {shown.length === 0 && <p className="j-list-sub">This instance declares no server.</p>}
          {shown.map((server) => (
            <label className="j-row-flex" key={server.name}>
              <input
                type="checkbox"
                name={`server-${server.name}`}
                checked={picked.includes(server.name)}
                onChange={() => toggle(server.name)}
              />
              <span>
                <strong>{server.name}</strong>
                {server.description !== server.name && (
                  <span className="j-list-sub"> {server.description}</span>
                )}
              </span>
            </label>
          ))}
        </fieldset>
        {warning !== "" && <p className="j-meta">{warning}</p>}
        <label className="j-field-label">
          its repositories, one a line
          <span className="j-field">
            <textarea
              name="repositories"
              rows={3}
              value={repositories}
              placeholder={`gitlab.example.net/${PLACEHOLDER}/games`}
              onChange={(event) => setRepositories(event.target.value)}
            />
          </span>
        </label>
        <label className="j-field-label">
          its start notes
          <span className="j-field">
            <textarea
              name="notes"
              rows={6}
              value={notes}
              placeholder="## Rules"
              onChange={(event) => setNotes(event.target.value)}
            />
          </span>
        </label>
        <p className="v-hint j-muted">
          {PLACEHOLDER} in a repository or in the notes becomes the id of the person who makes the
          workspace.
        </p>
        {error !== "" && <ErrorLine text={error} />}
        <div className="j-row-flex">
          <button className="j-btn primary" type="submit" disabled={busy}>
            Save
          </button>
          <button className="j-btn ghost" type="button" onClick={onClose}>
            Cancel
          </button>
        </div>
      </form>
    </div>
  );
}

/**
 * The Templates section: the workspace templates of the instance.
 *
 * A template holds the whole setup of a new workspace: the agent, the servers,
 * the repositories, the start notes, the notify setting and a default title. A
 * person picks one in the new workspace dialog and the workspace starts with
 * that setup. A person sees only the templates whose servers they may all use.
 *
 * Each row names the template, its servers, and how many workspaces were made
 * from it. A change or a delete leaves those workspaces as they are: each one
 * holds its own copy of the setup.
 */
export default function Templates() {
  const [answer, setAnswer] = useState<AdminTemplates | null>(null);
  const [error, setError] = useState<string>("");
  // The template in the editor, or null when it is closed.
  const [editing, setEditing] = useState<AdminTemplate | null>(null);
  // The name of the template the page is asking about before a delete.
  const [removing, setRemoving] = useState<string>("");
  const [busy, setBusy] = useState<boolean>(false);
  // Bumped after every write: the templates are read again.
  const [tick, setTick] = useState<number>(0);

  useEffect(() => {
    let live = true;
    getJson<AdminTemplates>("/admin/templates")
      .then((body) => {
        if (live) {
          setAnswer(body);
        }
      })
      .catch((exc: unknown) => {
        if (live) {
          setError(exc instanceof ApiError ? exc.message : "the templates did not load");
        }
      });
    return () => {
      live = false;
    };
  }, [tick]);

  async function remove(name: string): Promise<void> {
    setBusy(true);
    setError("");
    try {
      await postJson<Record<string, unknown>>(
        `/admin/templates/${encodeURIComponent(name)}/remove`,
        {},
      );
      setRemoving("");
    } catch (exc: unknown) {
      setError(exc instanceof ApiError ? exc.message : "that template was not deleted");
    }
    setBusy(false);
    setTick((count) => count + 1);
  }

  function row(template: AdminTemplate): ReactNode {
    const servers = template.servers.length === 0 ? "none" : template.servers.join(", ");
    return (
      <Fragment key={template.name}>
        <tr>
          <td>
            <span className="j-list-main">
              <span className="j-list-title">{template.name}</span>
              {template.description !== "" && (
                <span className="j-list-sub">{template.description}</span>
              )}
            </span>
          </td>
          <td>{servers}</td>
          <td>{template.workspaces}</td>
          <td className="v-user-actions">
            <button
              type="button"
              className="j-btn sm"
              onClick={() => setEditing(template)}
            >
              Edit
            </button>
            <button
              type="button"
              className="j-btn sm danger"
              onClick={() => setRemoving(template.name)}
            >
              Delete
            </button>
          </td>
        </tr>
        {removing === template.name && (
          <tr>
            <td colSpan={4}>
              <p className="v-user-form j-row-flex">
                Delete {template.name}? The workspaces made from it stay as they are.
                <button
                  className="j-btn sm danger"
                  type="button"
                  disabled={busy}
                  onClick={() => void remove(template.name)}
                >
                  Delete
                </button>
                <button className="j-btn sm ghost" type="button" onClick={() => setRemoving("")}>
                  Cancel
                </button>
              </p>
            </td>
          </tr>
        )}
      </Fragment>
    );
  }

  function table(): ReactNode {
    if (answer === null) {
      return <Spinner label="Loading the templates" />;
    }
    if (answer.templates.length === 0) {
      return <Empty text="this instance has no workspace template yet." />;
    }
    return (
      <div className="j-table-wrap">
        <table className="j-table">
          <thead>
            <tr>
              <th>Template</th>
              <th>Servers</th>
              <th>Workspaces</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>{answer.templates.map(row)}</tbody>
        </table>
      </div>
    );
  }

  return (
    <section className="j-stack">
      <div className="j-row-flex">
        <h2 className="j-label">workspace templates</h2>
        <span className="j-spacer" />
        <button className="j-btn primary sm" type="button" onClick={() => setEditing(blank())}>
          Add a template
        </button>
      </div>
      <p className="j-meta">
        A template holds the whole setup of a new workspace. A person picks one in the new workspace
        dialog, and sees only the templates whose servers they may all use.
      </p>
      {error !== "" && <ErrorLine text={error} />}
      {table()}
      {editing !== null && answer !== null && (
        <TemplateDialog
          template={editing}
          servers={answer.servers}
          agents={answer.agents}
          onClose={() => setEditing(null)}
          onSaved={() => setTick((count) => count + 1)}
        />
      )}
    </section>
  );
}
