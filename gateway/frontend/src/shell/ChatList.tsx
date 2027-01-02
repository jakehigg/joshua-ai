// The one list of threads, under the Chat item of the app navigation: the
// normal chat, the workspaces of the person with the newest activity first,
// a row that shows every one of them, and the button that makes a new one.
//
// The list is in the sidebar, which is a column from 760px and the drawer of
// the phone below it, so a person reaches every thread from every page and
// the chat screen itself holds no second list. A workspace row carries the
// two-person mark of a shared workspace, the charm of what is happening in it
// (WorkCharm.tsx) and the count of the rows this person has not read, in one
// column at the right edge; a long title truncates before them (viewer.css).
// While a long job of a workspace runs (`running`), the charm of that job
// stands in the name's place of the count, and the count comes back when the
// job ends and Joshua has written.
// Every link is `/chat/w/<id>`, the permanent address of a workspace.
//
// The list holds the workspaces that are open, and no closed one: the list of
// a person who closes a workspace every week would be mostly closed threads,
// so the Profile page lists those ("Archived workspaces", pages/Me.tsx) and is
// the one route to them. Which of the open ones the collapsed list shows:
//
// - An active one and a paused one, the newest activity first, up to RECENT of
//   them. A paused workspace is still a thread a person reads and writes in,
//   so it stands in the list; the header of the workspace says it is paused.
// - The workspace the person is in, always, in its place by activity or at the
//   end of the five when it is older than all of them. An open thread on
//   screen is never missing from the list; a closed one on screen is in no
//   row of it, and its own header says it is closed.
//
// "Show all" is kept in localStorage (try/catch; without it the list starts
// collapsed), so a person who opened the whole list keeps it open after a
// reload.
//
// "New workspace" goes to `/chat/new`, the page that holds the form
// (chat/NewWorkspacePage.tsx). The link carries the address the person is at,
// so Cancel on that page brings them back here.

import { useState } from "react";
import { Link, useLocation } from "react-router";

import {
  byActivity,
  linkOf,
  NEW_WORKSPACE_PATH,
  refLinkOf,
  type Workspace,
} from "../api/workspaces";
import { SharedMark } from "../chat/SharedMark";
import { WorkCharm } from "../chat/WorkCharm";
import { useWorkspaces } from "../chat/useWorkspaces";

/** How many workspaces the list shows before "Show all". */
export const RECENT = 5;

export const ALL_KEY = "joshua.chats.all";

function readAll(): boolean {
  try {
    return window.localStorage.getItem(ALL_KEY) === "1";
  } catch {
    return false;
  }
}

function saveAll(all: boolean): void {
  try {
    window.localStorage.setItem(ALL_KEY, all ? "1" : "0");
  } catch {
    // The choice holds for this screen only.
  }
}

export default function ChatList({
  chatPath,
  onNavigate,
}: {
  /** The address of the normal chat, `/chat/<person id>`. */
  chatPath: string;
  onNavigate?: () => void;
}) {
  const { pathname } = useLocation();
  const { list } = useWorkspaces();
  const [all, setAll] = useState(readAll);
  // The thread on screen: the permanent address of a workspace, or the
  // `<space>/<slug>` address a person may have opened it at.
  const here = (w: Workspace) => pathname === linkOf(w) || pathname === refLinkOf(w);
  const open = byActivity(list.filter((w) => w.status !== "archived"));
  // The collapsed list: the newest five, and the open workspace the person is
  // in when it is not one of them.
  const recent = open.slice(0, RECENT);
  const current = open.find((w) => here(w) && !recent.includes(w));
  const shown = all ? open : current ? [...recent, current] : recent;
  const more = open.length > RECENT;
  const showAll = (next: boolean) => {
    setAll(next);
    saveAll(next);
  };
  return (
    <div className="v-chats">
      <Link
        className="j-nav-item sub"
        to={chatPath}
        aria-current={pathname === chatPath ? "page" : undefined}
        onClick={onNavigate}
      >
        <span className="v-chat-name">Chat</span>
      </Link>
      {shown.map((w) => (
        <Link
          key={w.id}
          className="j-nav-item sub"
          to={linkOf(w)}
          aria-current={here(w) ? "page" : undefined}
          onClick={onNavigate}
        >
          <span className="v-chat-name">{w.title}</span>
          <span className="v-chat-marks">
            {w.shared && <SharedMark />}
            <WorkCharm charm={w.charm} />
            {(w.unread ?? 0) > 0 && !w.running && (
              <span className="v-chat-unread" aria-label={`${w.unread} unread`}>
                {w.unread}
              </span>
            )}
          </span>
        </Link>
      ))}
      {more && (
        <button
          type="button"
          className="j-nav-item sub v-chats-more"
          aria-expanded={all}
          onClick={() => showAll(!all)}
        >
          {all ? "Show less" : "Show all"}
        </button>
      )}
      <Link
        className="j-nav-item sub v-chats-new"
        to={NEW_WORKSPACE_PATH}
        state={{ from: pathname }}
        onClick={onNavigate}
      >
        + New workspace
      </Link>
    </div>
  );
}
