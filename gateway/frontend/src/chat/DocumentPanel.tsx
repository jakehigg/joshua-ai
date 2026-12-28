// The viewer's own pages, inside the chat.
//
// A click on a document shows this panel, from each of the three paths that
// name one: the `artifact` fence of a reply (ArtifactCard.tsx), a document
// link in the text of a reply (Markdown.tsx), and an item of a workspace
// (itemTarget.ts). Each one gives the panel the path of the document and
// nothing else (document.ts), so the kind of the document, the fence and the
// wording of the reply change nothing: the panel reads the document from the
// documents route of the viewer and shows its body.
//
// The panel is a same-origin
// <iframe> of the page the viewer serves at /documents/<owner>/<slug>, in its
// embed mode (`?embed=1`, pages/Document.tsx). There is no second renderer
// and no srcdoc. The embed page has no app shell, no breadcrumb and no head
// card: it is the body, with the `+` gutter for a comment per block and
// highlighted code (a document that is mostly one code block shows the code
// first, with a copy button). The status, the tags, the button that copies the
// source of the document, the Source fold and the Versions fold are in its
// closed Details fold, and `?rev=<sha>` opens an older version. An HTML
// artifact carries that copy button in the bar of its frame, which the embed
// page shows, so a reader of the panel copies the source from there. A comment made in the frame posts with the viewer's own CSRF
// token, to the viewer's own origin, so it lands on the document with no work
// here. The frame carries no `sandbox`: a sandbox would drop the cookie and
// the token the comment form needs.
//
// The panel header shows the stored title of the document, its path as a link
// to the document page of the viewer, and the close button. The one hint
// about the `+` is the hover text of the header.
//
// The read of the document also says whether it is there: a read that fails
// puts the reason and a Retry in the panel, in place of the frame, so the
// panel never stands with a header and nothing under it. Retry reads the
// document again and loads the frame again.
//
// An item of a workspace opens here too, so the chat tab never
// navigates. Another page of the viewer (/wiki/..., /assignments/...) is
// framed the same way, in PagePanel, with no reload and no watch. An address
// that cannot be framed, such as a GitHub pull request, shows a small card
// with an "Open in new tab" button. Only one view is open at a time: showing
// one closes the other.
//
// The layout: in a workspace the panel is a sheet over the workspace at every
// width (ItemSheet below), so the columns of the row keep the widths they had.
// In the normal chat it is a column beside the conversation on a desktop and a
// full-height sheet over it on a phone (index.css). The header is fixed, with
// the title and the close button, and the frame scrolls under it. The
// conversation stays mounted in each, so closing the panel gives back the
// scroll position it had.
//
// reload() is the refine loop inside one turn: the person comments on lines
// in the panel, says "apply them", and the finished answer carries the
// `artifact` fence of that same document (useTurn.ts). The frame then shows
// the new body, with a fresh cache-busting query. A fence naming another
// document reloads nothing.
//
// A change made outside this chat — by an assignment, or from another
// device — has no turn to tell of it, so the open panel also polls the
// viewer's JSON route for the document (useDocumentRead below).

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";
import { ApiError, errorText, fetchDocumentMeta, type DocumentMeta } from "../api/client";
import { documentAt, type Artifact } from "./document";
import { Divider } from "./Divider";
import type { CardTarget, ImageTarget, ItemTarget, PageTarget } from "./itemTarget";
import ErrorLine from "../ui/ErrorLine";

// How often an open panel asks the viewer whether its document changed.
export const POLL_MS = 15_000;

// The one line of affordance in the panel: what the `+` gutter is for.
export const COMMENT_HINT = "Comment on a block with +; Joshua reads the comments on the next turn.";

// What the panel says when the document cannot be read: this line, then what
// the viewer said. A call that got no answer at all has no reason of its own,
// so it says UNREACHABLE.
export const FAILED = "The document did not load";
export const UNREACHABLE = "the viewer could not be reached";

/** What the panel opens: an item of the workspace, or a card for it. */
export type OpenTarget = ItemTarget;

export type PanelView =
  | { type: "page"; page: PageTarget }
  | { type: "card"; card: CardTarget }
  | { type: "image"; image: ImageTarget };

export interface DocumentPanelState {
  /** The document the panel shows, or null when no panel is open. */
  shown: Artifact | null;
  /** The stored title of the open document, once the read has it. */
  title: string | null;
  /** Why the read of the open document failed, or null while it stands. */
  error: string | null;
  /**
   * How often the frame was loaded again since the panel opened: by a turn
   * that wrote the document, by the watch that saw it change, or by Retry.
   */
  reloads: number;
  /** A page or a card of a workspace item, or null. Never set with `shown`. */
  view: PanelView | null;
  /** True inside a chat screen, where the panel exists; false outside one. */
  live: boolean;
  show: (artifact: Artifact) => void;
  /** Open what an item points at: a document, a page of the viewer, or a card. */
  open: (target: OpenTarget) => void;
  close: () => void;
  /** Reload the frame, when `path` is the document the panel has open. */
  reload: (path: string) => void;
  /** Read the open document again, after a read that failed. */
  retry: () => void;
}

const CLOSED: DocumentPanelState = {
  shown: null,
  title: null,
  error: null,
  reloads: 0,
  view: null,
  live: false,
  show: () => undefined,
  open: () => undefined,
  close: () => undefined,
  reload: () => undefined,
  retry: () => undefined,
};

const Context = createContext<DocumentPanelState>(CLOSED);

// The read of the open document: it gives the panel the stored title of the
// document, and the reason when the document cannot be read, and it is the
// watch of the panel. While the panel is open and the tab is visible, it asks
// the viewer every POLL_MS whether the open document's `updated` stamp
// changed, and reloads the frame once when it did. This catches the change a
// turn of this chat does not make.
//
// The timer runs for an open panel in a visible tab only: it stops when the
// panel closes and when the tab goes away, and starts again when the tab
// comes back, the way useHistory.ts refreshes on visibility. A start asks at
// once, so a change made while the tab was away shows as it comes back.
//
// `reloads` is a dependency: each reload of the frame, by a turn, by this
// timer or by Retry, starts the read again, and its first answer is the new
// baseline. So a document the turn just wrote is not loaded a second time. A
// read that fails changes no baseline and reloads nothing; it reports its
// reason, and the next answer that comes takes the reason away again.
function useDocumentRead(
  url: string | undefined,
  reloads: number,
  reload: () => void,
  onRead: (meta: DocumentMeta | null, error: string | null) => void,
): void {
  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  const readRef = useRef(onRead);
  readRef.current = onRead;
  useEffect(() => {
    if (!url) return undefined;
    let timer: ReturnType<typeof setInterval> | undefined;
    let pending: AbortController | null = null;
    let seen: string | null = null;
    let gone = false;

    const ask = async () => {
      const controller = new AbortController();
      pending = controller;
      let meta: DocumentMeta | null = null;
      let error: string | null = null;
      try {
        meta = await fetchDocumentMeta(url, controller.signal);
      } catch (exc: unknown) {
        // What the viewer said, when it answered at all.
        error = exc instanceof ApiError ? errorText(exc, UNREACHABLE) : UNREACHABLE;
      }
      if (pending === controller) pending = null;
      if (gone || controller.signal.aborted) return;
      readRef.current(meta, error);
      if (!meta?.updated) return;
      if (seen !== null && meta.updated !== seen) reloadRef.current();
      seen = meta.updated;
    };
    const start = () => {
      if (timer !== undefined) return;
      timer = setInterval(() => void ask(), POLL_MS);
      void ask();
    };
    const stop = () => {
      clearInterval(timer);
      timer = undefined;
      pending?.abort();
      pending = null;
    };
    const onVisibility = () => (document.visibilityState === "visible" ? start() : stop());

    if (document.visibilityState === "visible") start();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      gone = true;
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [url, reloads]);
}

/** The panel state of a chat screen; the screen puts it in the context. */
export function useDocumentPanelState(): DocumentPanelState {
  const [shown, setShown] = useState<Artifact | null>(null);
  const [view, setView] = useState<PanelView | null>(null);
  const [reloads, setReloads] = useState(0);
  // reload() is called from a turn's `done`, and must not change with each
  // render of the screen, so it reads the open document from a ref.
  const shownRef = useRef<Artifact | null>(null);
  shownRef.current = shown;
  const show = useCallback((artifact: Artifact) => {
    setShown(artifact);
    setView(null);
    setReloads(0);
  }, []);
  const open = useCallback(
    (target: OpenTarget) => {
      if (target.type === "document") return show(target.artifact);
      setShown(null);
      setReloads(0);
      setView(
        target.type === "page"
          ? { type: "page", page: target.page }
          : target.type === "image"
            ? { type: "image", image: target.image }
            : { type: "card", card: target.card },
      );
    },
    [show],
  );
  const close = useCallback(() => {
    setShown(null);
    setView(null);
  }, []);
  const bump = useCallback(() => setReloads((n) => n + 1), []);
  // A turn names the document it wrote by its path, which carries the
  // extension the fence had. The page of the document is the one key both
  // forms of a path agree on, so the match is made there.
  const reload = useCallback(
    (path: string) => {
      const url = documentAt(path)?.url;
      if (url !== undefined && shownRef.current?.url === url) bump();
    },
    [bump],
  );
  const [read, setRead] = useState<{ title: string | null; error: string | null }>({
    title: null,
    error: null,
  });
  // A new document is a new read: no title and no error of the one before.
  useEffect(() => setRead({ title: null, error: null }), [shown?.url]);
  // An answer that says what the one before it said changes nothing, so a
  // poll of an open panel renders the screen again only on a real change.
  const onRead = useCallback((meta: DocumentMeta | null, error: string | null) => {
    setRead((was) => {
      const title = meta?.title.trim() || null;
      return was.title === title && was.error === error ? was : { title, error };
    });
  }, []);
  // Retry takes the reason away and loads the frame again, which starts the
  // read again (`reloads`).
  const retry = useCallback(() => {
    setRead((was) => ({ ...was, error: null }));
    bump();
  }, [bump]);
  useDocumentRead(shown?.url, reloads, bump, onRead);
  return useMemo(
    () => ({
      shown,
      title: read.title,
      error: read.error,
      reloads,
      view,
      live: true,
      show,
      open,
      close,
      reload,
      retry,
    }),
    [shown, read, reloads, view, show, open, close, reload, retry],
  );
}

/** The panel a card opens. Outside a chat screen, a card opens nothing. */
export function useDocumentPanel(): DocumentPanelState {
  return useContext(Context);
}

export function DocumentPanelProvider({
  panel,
  children,
}: {
  panel: DocumentPanelState;
  children: ReactNode;
}) {
  return <Context.Provider value={panel}>{children}</Context.Provider>;
}

// The src of the frame: the document's page, with a cache-busting query
// once the turn wrote the document again.
function frameSrc(artifact: Artifact, reloads: number): string {
  return reloads > 0 ? `${artifact.url}?embed=1&r=${reloads}` : `${artifact.url}?embed=1`;
}

/** The title of a view, for its header and for the name of the sheet. */
export function viewTitle(view: PanelView): string {
  return view.type === "page" ? view.page.title : view.type === "image" ? view.image.title : view.card.title;
}

/**
 * The full-screen toggle of the sheet, in the header of the panel. It is drawn
 * only inside the sheet, where a panel has a size to change.
 */
function FullToggle({ full, onFull }: { full: boolean; onFull: () => void }) {
  return (
    <button
      type="button"
      className="doc-panel-expand"
      aria-label={full ? "Leave full screen" : "Full screen"}
      aria-pressed={full}
      onClick={onFull}
    >
      ⤢
    </button>
  );
}

export function DocumentPanel({
  artifact,
  reloads = 0,
  title = null,
  error = null,
  onRetry,
  onClose,
  full = false,
  onFull,
}: {
  artifact: Artifact;
  reloads?: number;
  /** The stored title of the document, or null until the read has it. */
  title?: string | null;
  /** Why the read of the document failed, or null while it stands. */
  error?: string | null;
  /** Read the document again; none where nothing reads it. */
  onRetry?: () => void;
  onClose: () => void;
  /** True while the sheet takes the whole window. */
  full?: boolean;
  /** Turn full screen on or off; none outside the sheet. */
  onFull?: () => void;
}) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const src = frameSrc(artifact, reloads);
  const shownTitle = title ?? artifact.slug;
  // On a phone the panel covers the conversation, so the keyboard and a
  // reader must land in it, on the control that closes it again.
  useEffect(() => {
    closeRef.current?.focus();
  }, [artifact.url]);
  return (
    <aside className="doc-panel" aria-label={`${artifact.slug}, the document`}>
      <header className="doc-panel-header" title={COMMENT_HINT}>
        <span className="doc-panel-head">
          <span className="doc-panel-title">{shownTitle}</span>
          {/* The path is the link to the document page of the viewer. */}
          <a
            className="doc-panel-path"
            href={artifact.url}
            target="_blank"
            rel="noopener noreferrer"
          >
            {artifact.path}
          </a>
        </span>
        {onFull && <FullToggle full={full} onFull={onFull} />}
        <button
          type="button"
          ref={closeRef}
          className="doc-panel-close"
          aria-label="Close the document"
          onClick={onClose}
        >
          ✕
        </button>
      </header>
      {error === null ? (
        /* A new document, and a reload of this one, is a new frame, not a
           navigation of this one, which would put the document in the
           browser's own history. */
        <iframe
          key={src}
          className="doc-panel-frame"
          src={src}
          title={`${artifact.slug}, the document page`}
        />
      ) : (
        /* The document could not be read: the reason, and Retry, in place of
           the frame. */
        <div className="doc-panel-failed">
          <ErrorLine text={`${FAILED}: ${error}`} />
          <button type="button" className="doc-panel-retry" onClick={onRetry}>
            Retry
          </button>
        </div>
      )}
    </aside>
  );
}

// A photo of a message or of a workspace item shows as an image view in the
// same sheet. Any other page of the viewer — a wiki page, an assignment, a
// PDF the viewer serves inline — is framed, and an address that cannot be
// framed shows as a card. Same sheet and header as the document panel: the
// title, "Open full page" for the address of the view, the full-screen toggle
// of the sheet, and the X. A card has no page of its own, so its one address
// is the "Open in new tab" button of the card.
export function PagePanel({
  view,
  onClose,
  full = false,
  onFull,
}: {
  view: PanelView;
  onClose: () => void;
  /** True while the sheet takes the whole window. */
  full?: boolean;
  /** Turn full screen on or off; none outside the sheet. */
  onFull?: () => void;
}) {
  const closeRef = useRef<HTMLButtonElement>(null);
  const title = viewTitle(view);
  const key =
    view.type === "page" ? view.page.url : view.type === "image" ? view.image.url : view.card.title;
  // The page of the item itself: the framed page, or the photo. A card has
  // none, and offers its address in the card instead.
  const page = view.type === "page" ? view.page.url : view.type === "image" ? view.image.url : "";
  useEffect(() => {
    closeRef.current?.focus();
  }, [view]);
  return (
    <aside className="doc-panel" aria-label={`${title}, the item`}>
      <header className="doc-panel-header">
        <span className="doc-panel-title">{title}</span>
        {page && (
          <a className="doc-panel-full" href={page} target="_blank" rel="noopener noreferrer">
            Open full page
          </a>
        )}
        {onFull && <FullToggle full={full} onFull={onFull} />}
        <button
          type="button"
          ref={closeRef}
          className="doc-panel-close"
          aria-label="Close the item"
          onClick={onClose}
        >
          ✕
        </button>
      </header>
      {view.type === "page" ? (
        <iframe key={key} className="doc-panel-frame" src={view.page.url} title={`${title}, the page`} />
      ) : view.type === "image" ? (
        <div className="image-view" key={key}>
          <img src={view.image.url} alt={title} />
        </div>
      ) : (
        <div className="item-card">
          <span className="item-card-kind">{view.card.kindLabel}</span>
          <h2 className="item-card-title">{view.card.title}</h2>
          {view.card.address && <p className="item-card-address">{view.card.address}</p>}
          {view.card.external && (
            <a
              className="item-card-open"
              href={view.card.external}
              target="_blank"
              rel="noopener noreferrer"
            >
              Open in new tab
            </a>
          )}
        </div>
      )}
    </aside>
  );
}

// An item of a workspace over the workspace: the panel above, in a sheet in
// the middle of the screen, with the workspace dimmed behind it and still
// mounted. The conversation and the item list keep the widths they had, so
// opening an item moves nothing in the row (ChatPage.tsx).
//
// The sheet is a dialog: the focus starts on the close button of the panel and
// the Tab key stays inside it, a click on the dim area closes it, Escape
// closes it (the key handler of the chat screen), and the row that opened it
// takes the focus back. The toggle in the header puts the sheet full screen,
// over the whole window. From 900px the handle at its left edge sizes it, and
// the width is kept per browser (Divider.tsx, widths.ts).
//
// It holds what the column holds: the document frame, the framed page of the
// viewer, the image view and the card of an address that cannot be framed.

/** The stops of the Tab key inside the sheet, in the order they stand in. */
const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select, textarea, iframe, [tabindex]:not([tabindex="-1"])';

export function ItemSheet({ panel }: { panel: DocumentPanelState }) {
  const [full, setFull] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  // Read while the sheet renders for the first time, before the panel inside
  // it takes the focus: this is the row that opened the item.
  const [opener] = useState(() => document.activeElement as HTMLElement | null);
  useEffect(
    () => () => {
      if (opener && document.contains(opener)) opener.focus();
    },
    [opener],
  );
  const onKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "Tab" || !box.current) return;
    const stops = [...box.current.querySelectorAll<HTMLElement>(FOCUSABLE)];
    const first = stops[0];
    const last = stops[stops.length - 1];
    if (!first || !last) return;
    const here = document.activeElement;
    if (e.shiftKey && (here === first || !box.current.contains(here))) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && here === last) {
      e.preventDefault();
      first.focus();
    }
  };
  const name = panel.shown
    ? (panel.title ?? panel.shown.slug)
    : panel.view
      ? viewTitle(panel.view)
      : "The item";
  const onFull = useCallback(() => setFull((on) => !on), []);
  return (
    <div className="item-sheet">
      <div className="scrim scrim-sheet" data-testid="sheet-backdrop" onClick={panel.close} />
      <div
        ref={box}
        className={`item-sheet-box${full ? " full" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-label={name}
        onKeyDown={onKeyDown}
      >
        {panel.shown ? (
          <DocumentPanel
            artifact={panel.shown}
            reloads={panel.reloads}
            title={panel.title}
            error={panel.error}
            onRetry={panel.retry}
            onClose={panel.close}
            full={full}
            onFull={onFull}
          />
        ) : panel.view ? (
          <PagePanel view={panel.view} onClose={panel.close} full={full} onFull={onFull} />
        ) : null}
        {!full && <Divider panel="sheet" label="Resize the item" factor={2} />}
      </div>
    </div>
  );
}
