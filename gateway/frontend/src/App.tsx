import { useEffect, useState, type ReactNode } from "react";
import { Navigate, Route, Routes, useLocation, useNavigate, useParams } from "react-router";

import { ApiError, getJson } from "./api/client";
import { NEW_WORKSPACE_PATH } from "./api/workspaces";
import Admin, { ADMIN_SECTION } from "./pages/Admin";
import Assignment from "./pages/Assignment";
import { ChatPage, WorkspaceLink, WorkspacePage } from "./chat/ChatPage";
import { ChatHome } from "./chat/Home";
import { NewWorkspacePage } from "./chat/NewWorkspacePage";
import Assignments from "./pages/Assignments";
import Document from "./pages/Document";
import Documents from "./pages/Documents";
import Edit from "./pages/Edit";
import FileRedirect, { type WikiFileData } from "./pages/FileRedirect";
import Journal from "./pages/Journal";
import JournalDay from "./pages/JournalDay";
import Links from "./pages/Links";
import Me from "./pages/Me";
import New from "./pages/New";
import Saved from "./pages/Saved";
import SavedAssignment from "./pages/SavedAssignment";
import Search from "./pages/Search";
import SignIn, { type AuthMethod } from "./pages/SignIn";
import Usage from "./pages/Usage";
import WikiFolder, { type WikiFolderData } from "./pages/WikiFolder";
import WikiPage, { type WikiPageData } from "./pages/WikiPage";
import Shell, {
  SessionContext,
  SessionWaitingContext,
  useSession,
  type Session,
} from "./shell/Shell";
import ErrorLine from "./ui/ErrorLine";
import Spinner from "./ui/Spinner";

/** The answer of `GET /api/v1/wiki`, by what the path names. */
type Answer = WikiPageData | WikiFolderData | WikiFileData;

/**
 * One address of the content: the page, the folder, or the file at it.
 *
 * The splat of the route is the path under the root, so the address is the
 * root-relative path the JSON route reads. A trailing slash and a path that
 * names a directory both answer a folder, because the route answers by what
 * the path is.
 */
function Content({ root }: { root: string }) {
  const splat = useParams()["*"] ?? "";
  const path = `${root}/${splat}`;
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [error, setError] = useState<string>("");

  useEffect(() => {
    let live = true;
    setAnswer(null);
    setError("");
    getJson<Answer>(`/wiki?path=${encodeURIComponent(path)}`)
      .then((body) => {
        if (live) {
          setAnswer(body);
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
  }, [path]);

  if (error !== "") {
    return (
      <Shell section={root === "wiki" ? "wiki" : ""}>
        <ErrorLine text={error} />
      </Shell>
    );
  }
  if (answer === null) {
    return (
      <Shell section={root === "wiki" ? "wiki" : ""}>
        <Spinner label="Loading the page" />
      </Shell>
    );
  }
  if (answer.kind === "page") {
    return <WikiPage page={answer} />;
  }
  if (answer.kind === "folder") {
    return <WikiFolder folder={answer} />;
  }
  return <FileRedirect file={answer} />;
}

/** The address of the sign-in page, the one page that needs no session. */
const SIGN_IN = "/sign-in";

/** What the app knows about the session of this browser while it reads it. */
type Gate = { at: "waiting" } | { at: "app"; session: Session | null } | { at: "sign-in" };

/**
 * The session of this browser, for every page under it.
 *
 * `GET /api/v1/session` is the one call that says who is signed in, so the
 * app makes it once and the shell reads the answer from the context instead
 * of asking again. A 401 means that nobody is signed in: the app goes to the
 * sign-in page, rather than letting each page draw the refusal. On an
 * anonymous instance that 401 cannot happen, because every request is served
 * as the anonymous identity, so a refusal there is other trouble and each
 * page shows its own error as before.
 *
 * The page is rendered while that call is still out: the route alone says
 * which screen it is, so the first paint waits for no answer. Until the
 * answer is there the session of the context is null and `SessionWaiting` is
 * true, so a screen that needs the person waits for it and the shell draws
 * its navigation as soon as it arrives. A browser with no session is then
 * sent to the sign-in page.
 *
 * The sign-in page itself is not gated: it is what a person without a
 * session is sent to.
 */
function SignedIn({ children }: { children: ReactNode }) {
  const atSignIn = useLocation().pathname === SIGN_IN;
  const [gate, setGate] = useState<Gate>({ at: "waiting" });

  useEffect(() => {
    if (atSignIn) {
      // Forget the verdict of the last visit. A sign-in changes the answer,
      // and a stale "sign-in" here would send the browser straight back to
      // the form on the first render after it.
      setGate({ at: "waiting" });
      return undefined;
    }
    let live = true;
    const settle = (next: Gate) => {
      if (live) {
        setGate(next);
      }
    };
    getJson<Session>("/session")
      .then((answer) => settle({ at: "app", session: answer }))
      .catch(async (exc: unknown) => {
        if (!(exc instanceof ApiError) || exc.status !== 401) {
          settle({ at: "app", session: null });
          return;
        }
        const auth = await getJson<AuthMethod>("/auth-method").catch(() => null);
        settle(auth?.method === "anonymous" ? { at: "app", session: null } : { at: "sign-in" });
      });
    return () => {
      live = false;
    };
  }, [atSignIn]);

  if (atSignIn) {
    return <>{children}</>;
  }
  if (gate.at === "sign-in") {
    return <Navigate to={SIGN_IN} replace />;
  }
  const waiting = gate.at === "waiting";
  return (
    <SessionContext.Provider value={waiting ? null : gate.session}>
      <SessionWaitingContext.Provider value={waiting}>{children}</SessionWaitingContext.Provider>
    </SessionContext.Provider>
  );
}

/** The one role that may see the admin area. */
const OWNER_ROLE = "owner";

/** What a person who is not the owner reads at an admin address. */
export const NOT_THE_OWNER = "Only the owner may read the admin pages.";

/**
 * The admin area, for the owner and for nobody else.
 *
 * The role comes from the session the app already read. Another person reads
 * one line that says whose the page is, in the shape every page a person may
 * not read uses, so a member sees the reason instead of an empty window. A
 * browser with no session has no role to read, so it goes to the sign-in
 * page, as it does at every other address. The routes behind the page refuse
 * anybody else as well, so this is the sight of it and not the guard of it.
 *
 * The role comes with the session, so until that answer is there the page is
 * the shell and a spinner: a session on its way is not a person without a
 * role.
 */
function OwnerOnly({ children }: { children: ReactNode }) {
  const { session, waiting } = useSession();
  if (waiting) {
    return (
      <Shell section={ADMIN_SECTION}>
        <Spinner label="Loading Joshua" />
      </Shell>
    );
  }
  if (session === null) {
    return <Navigate to={SIGN_IN} replace />;
  }
  if (session.person.role !== OWNER_ROLE) {
    return (
      <Shell section={ADMIN_SECTION}>
        <ErrorLine text={NOT_THE_OWNER} />
      </Shell>
    );
  }
  return <>{children}</>;
}

/** The key of the chat in the sections of the session. */
const CHAT_SECTION = "chat";

/**
 * `/`: the chat, the opening page of the viewer.
 *
 * The chat of a person is at `/chat/<their id>`, and the session names that
 * address, so this waits for the session and then sends the browser there.
 * The shell is already on the screen while it waits, so the wait is the
 * navigation filling in and not an empty window.
 *
 * An instance where this person has no chat — the section is not in the
 * session, as it is not for the anonymous identity of an open viewer — opens
 * the wiki instead, so `/` is always a page of the app.
 */
function ChatRoot() {
  const { session, waiting } = useSession();
  if (waiting) {
    return (
      <Shell section={CHAT_SECTION}>
        <Spinner label="Loading the chat" />
      </Shell>
    );
  }
  const chat = (session?.sections ?? []).find((item) => item.key === CHAT_SECTION);
  return <Navigate to={chat?.path ?? "/wiki/"} replace />;
}

/** The message the service worker sends when a notification was tapped. */
const NAVIGATE = "joshua:navigate";

/** True for an address this app renders itself: a path, and not another site. */
function inApp(url: unknown): url is string {
  return typeof url === "string" && url.startsWith("/") && !url.startsWith("//");
}

/**
 * The address a tap on a notification asks for.
 *
 * The worker of the installed app (`public/sw.js`) does not send the window
 * anywhere itself: Safari in a home-screen app has no `WindowClient.navigate`,
 * and `openWindow` there only brings the app to the front on the page it
 * already shows. So the worker focuses the window and sends it one message,
 * and the app routes. It is the router of the whole app that routes, so the
 * listener lives here, beside the routes.
 *
 * Only a path of this app is followed. Another origin and any other message
 * are ignored, as the worker already ignores an address of another site.
 */
function useNotificationRoute(): void {
  const navigate = useNavigate();

  useEffect(() => {
    if (!("serviceWorker" in navigator)) {
      return undefined;
    }
    const container = navigator.serviceWorker;
    const onMessage = (event: MessageEvent) => {
      const data = event.data as { type?: unknown; url?: unknown } | null;
      if (!data || data.type !== NAVIGATE || !inApp(data.url)) {
        return;
      }
      navigate(data.url);
    };
    container.addEventListener("message", onMessage);
    return () => {
      container.removeEventListener("message", onMessage);
    };
  }, [navigate]);
}

/**
 * The routes of the app. Every screen of the viewer is here: there is no
 * other renderer. An address that no route claims renders an empty page,
 * because the server has no page of its own behind this app.
 */
export default function App() {
  useNotificationRoute();

  return (
    <SignedIn>
      <Routes>
        <Route path={SIGN_IN} element={<SignIn />} />
        <Route path="/" element={<ChatRoot />} />
        <Route path="/wiki/*" element={<Content root="wiki" />} />
        <Route path="/shared/*" element={<Content root="shared" />} />
        <Route path="/attachments/*" element={<Content root="attachments" />} />
        <Route path="/assignments" element={<Assignments />} />
        <Route path="/assignments/saved" element={<Saved />} />
        <Route path="/assignments/saved/:id" element={<SavedAssignment />} />
        <Route path="/assignments/:id" element={<Assignment />} />
        <Route path="/documents" element={<Documents />} />
        <Route path="/documents/:owner/:slug" element={<Document />} />
        <Route path="/journal" element={<Journal />} />
        <Route path="/journal/:year/:month/:day" element={<JournalDay />} />
        <Route path="/search" element={<Search />} />
        <Route path="/usage" element={<Usage />} />
        <Route path="/links" element={<Links />} />
        <Route path="/edit/*" element={<Edit />} />
        <Route path="/new" element={<New />} />
        <Route path="/chat" element={<ChatHome />} />
        <Route path={NEW_WORKSPACE_PATH} element={<NewWorkspacePage />} />
        <Route path="/chat/w/:space/:slug" element={<WorkspacePage />} />
        <Route path="/chat/w/:ref" element={<WorkspaceLink />} />
        <Route path="/chat/:person" element={<ChatPage />} />
        <Route path="/me" element={<Me />} />
        <Route
          path="/admin"
          element={
            <OwnerOnly>
              <Admin />
            </OwnerOnly>
          }
        />
        <Route
          path="/admin/users"
          element={
            <OwnerOnly>
              <Admin />
            </OwnerOnly>
          }
        />
        <Route
          path="/admin/templates"
          element={
            <OwnerOnly>
              <Admin />
            </OwnerOnly>
          }
        />
        <Route
          path="/admin/instance"
          element={
            <OwnerOnly>
              <Admin />
            </OwnerOnly>
          }
        />
      </Routes>
    </SignedIn>
  );
}
