import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { ApiError, getJson, type Person } from "../api/client";
import { byActivity, changeWorkspace, linkOf, type Workspace } from "../api/workspaces";
import { useWorkspaces } from "../chat/useWorkspaces";
import Shell from "../shell/Shell";
import Empty from "../ui/Empty";
import ErrorLine from "../ui/ErrorLine";
import Page from "../ui/Page";
import Spinner from "../ui/Spinner";
import ProfileSettings from "./ProfileSettings";

/** One attachment of the person, as `GET /api/v1/me` sends it. */
export interface Attachment {
  path: string;
  url: string;
}

/** The answer of `GET /api/v1/me`. */
export interface MePerson {
  person: Person;
  profile_url: string | null;
  attachments: Attachment[];
}

function Attachments({ items }: { items: Attachment[] }) {
  return (
    <>
      <h2 className="j-label">attachments</h2>
      {items.length === 0 ? (
        <Empty />
      ) : (
        <ul className="tree">
          {items.map((item) => (
            <li key={item.path}>
              <a href={item.url}>{item.path}</a>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/** The day a workspace was closed, as core stamps it, or "" when it has none. */
const archivedDay = (workspace: Workspace): string => (workspace.archived_at ?? "").slice(0, 10);

/**
 * The closed workspaces of the person, the newest activity first, with the day
 * each one was closed and how many there are.
 *
 * This is the one route to a closed workspace: the list of the threads in the
 * sidebar holds the open ones only (shell/ChatList.tsx). A closed workspace
 * still opens at its own address, where the thread and the items are read and
 * no turn is written. "Unarchive" opens it again, as the header of the
 * workspace does.
 */
function ArchivedWorkspaces() {
  const { list, reload } = useWorkspaces();
  const [error, setError] = useState<string>("");
  const archived = byActivity(list.filter((w) => w.status === "archived"));

  const unarchive = (workspace: Workspace) => {
    changeWorkspace(workspace.id, { status: "active" })
      .then(() => reload())
      .catch((exc: unknown) => {
        setError(exc instanceof ApiError ? exc.message : "the workspace did not open again");
      });
  };

  return (
    <>
      <h2 className="j-label">archived workspaces ({archived.length})</h2>
      {error !== "" && <ErrorLine text={error} />}
      {archived.length === 0 ? (
        <Empty text="no archived workspace." />
      ) : (
        <ul className="tree">
          {archived.map((workspace) => (
            <li key={workspace.id} className="v-archived">
              <Link to={linkOf(workspace)}>{workspace.title}</Link>
              {archivedDay(workspace) !== "" && (
                <span className="j-meta">archived {archivedDay(workspace)}</span>
              )}
              <button className="j-btn sm" type="button" onClick={() => unarchive(workspace)}>
                Unarchive
              </button>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/**
 * `/me`, "Profile" in the navigation: the page of the person who signed in.
 * It holds the settings of that person (their secret, their instructions to
 * Joshua, and their journal consent), then the link to their profile page,
 * the link to the journal, their archived workspaces and their recent
 * attachments. The tree of the wiki is on the wiki page, not here. The
 * anonymous identity is no person on disk, so it gets no profile link, no
 * workspace and no attachments.
 */
export default function Me() {
  const [me, setMe] = useState<MePerson | null>(null);
  const [error, setError] = useState<string>("");

  useEffect(() => {
    let live = true;
    getJson<MePerson>("/me")
      .then((answer) => {
        if (live) {
          setMe(answer);
          document.title = answer.person.name;
        }
      })
      .catch((exc: unknown) => {
        if (live) {
          setError(exc instanceof ApiError ? exc.message : "the page did not load");
        }
      });
    return () => {
      live = false;
    };
  }, []);

  if (error !== "") {
    return (
      <Shell section="me">
        <ErrorLine text={error} />
      </Shell>
    );
  }
  if (me === null) {
    return (
      <Shell section="me">
        <Spinner label="Loading your profile" />
      </Shell>
    );
  }
  // The anonymous identity is the one person with no profile page, and it has
  // no attachments folder either.
  const anonymous = me.profile_url === null;
  return (
    <Shell section="me">
      <Page title={me.person.name}>
        <p className="j-meta">
          {me.profile_url !== null && (
            <>
              <a href={me.profile_url}>profile</a> ·{" "}
            </>
          )}
          <a href="/journal">journal</a>
        </p>
        {!anonymous && <ProfileSettings />}
        {!anonymous && <ArchivedWorkspaces />}
        {!anonymous && <Attachments items={me.attachments} />}
      </Page>
    </Shell>
  );
}
