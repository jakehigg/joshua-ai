// What the panel shows for a workspace item. The chat tab never navigates: an
// item always opens inside the chat screen, in one of three ways.
//
//   document  a document or an artifact, framed with the reload and watch
//             behaviour of DocumentPanel.
//   page      any other page of the viewer (a same-origin path), framed.
//   card      an address that cannot be framed (an external link, or no
//             address at all): a small preview with an "Open in new tab"
//             button for an http(s) address.
//
// The backend writes a document item with the ref `documents/<owner>/<slug>.md`
// (an artifact: `.html`) and the url `/documents/<owner>/<slug>`. A person can
// also add an item by hand, so the ref or the url alone may be all there is.
// An item whose url is unsafe (javascript:, data:, ...) gets no target, and
// the list shows it as text.

import type { WorkspaceItem } from "../api/workspaces";
import { type Artifact } from "./ArtifactCard";
import { safeHref } from "./links";

export interface PageTarget {
  /** A same-origin path of the viewer, framed by the panel. */
  url: string;
  title: string;
  kindLabel: string;
}

export interface CardTarget {
  title: string;
  kindLabel: string;
  /** What the item points at, shown as text. Empty when nothing is known. */
  address: string;
  /** Set for an http(s) address: the target of "Open in new tab". */
  external: string | null;
}

export interface ImageTarget {
  /** A same-origin path of the viewer that serves the image. */
  url: string;
  title: string;
}

export type ItemTarget =
  | { type: "document"; artifact: Artifact }
  | { type: "image"; image: ImageTarget }
  | { type: "page"; page: PageTarget }
  | { type: "card"; card: CardTarget };

const KIND_NAMES: Record<string, string> = {
  document: "Document",
  artifact: "Artifact",
  plan: "Plan",
  wiki: "Wiki page",
  tasks_project: "Task project",
  task: "Task",
  assignment: "Assignment",
  developer_task: "Developer task",
  pr: "Pull request",
  link: "Link",
  file: "File",
  repo: "Repository",
};

export function kindName(kind: string): string {
  return KIND_NAMES[kind] ?? kind;
}

const NAME = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;

// `documents/<owner>/<slug>` with or without a leading `/` and an extension
// (.md, .html), or null. The path keeps the real extension. When the text has
// none (a url), the kind decides: an artifact is .html, anything else .md.
function documentOf(text: string, kind: string): Artifact | null {
  const parts = text.trim().replace(/^\//, "").split("?")[0]!.split("/");
  if (parts.length !== 3 || parts[0] !== "documents") return null;
  const owner = parts[1]!;
  const file = parts[2]!;
  const ext = /\.(md|html)$/.exec(file)?.[1] ?? (kind === "artifact" ? "html" : "md");
  const slug = file.replace(/\.(md|html)$/, "");
  if (!NAME.test(owner) || !NAME.test(slug)) return null;
  return { path: `documents/${owner}/${slug}.${ext}`, slug, url: `/documents/${owner}/${slug}` };
}

function viewerPath(url: string): boolean {
  return url.startsWith("/");
}

// The viewer page of an item that has no url, when the viewer has one. The ref
// of a wiki page is its path, with or without the `wiki/` root (the agent
// usually writes the KB path, `wiki/recipes/x.md`). The viewer address holds
// the root once: `/wiki/recipes/x.md`.
function fallbackPath(item: WorkspaceItem): string | null {
  const ref = item.ref.trim();
  if (item.kind === "assignment" && /^\d+$/.test(ref)) return `/assignments/${ref}`;
  if (item.kind === "wiki" && ref.endsWith(".md") && !ref.startsWith("/") && !ref.includes("..")) {
    const path = ref.replace(/^wiki\//, "");
    return `/wiki/${path.split("/").map(encodeURIComponent).join("/")}`;
  }
  return null;
}

const IMAGE_EXT = /\.(jpe?g|png|gif|webp|heic|avif)$/i;

/** True for a path or address that ends in an image extension. */
export function isImagePath(text: string): boolean {
  return IMAGE_EXT.test(text.trim().split("?")[0] ?? "");
}

/** A `file` item that is a photo the viewer can serve: it has a viewer path. */
export function isImageItem(item: WorkspaceItem): boolean {
  const url = item.url?.trim() ?? "";
  return item.kind === "file" && url.startsWith("/") && !url.startsWith("//") && (isImagePath(url) || isImagePath(item.ref));
}

/**
 * What an item points at, as one key: the document path, the address of a
 * page or a photo, or the ref of an item that opens nothing. Two rows with
 * the same key are the same thing, whatever their kind, so the panel shows
 * one of them (ItemPanel.tsx).
 */
export function targetKey(item: WorkspaceItem): string {
  const target = itemTarget(item);
  if (target === null) return item.ref.trim();
  if (target.type === "document") return target.artifact.path;
  if (target.type === "image") return target.image.url;
  if (target.type === "page") return target.page.url;
  return target.card.address || item.ref.trim();
}

export function itemTarget(item: WorkspaceItem): ItemTarget | null {
  const title = item.title.trim() || item.ref;
  const kindLabel = kindName(item.kind);
  const isDoc = item.kind === "document" || item.kind === "artifact";
  const raw = item.url?.trim() ?? "";
  const href = safeHref(raw);
  if (raw && !href) return null;

  if (isImageItem(item) && href) return { type: "image", image: { url: href, title } };

  const artifact =
    (isDoc ? documentOf(item.ref, item.kind) : null) ?? (href && viewerPath(href) ? documentOf(href, item.kind) : null);
  if (artifact) return { type: "document", artifact };

  const path = href && viewerPath(href) ? href : href ? null : fallbackPath(item);
  if (path) return { type: "page", page: { url: path, title, kindLabel } };

  return {
    type: "card",
    card: {
      title,
      kindLabel,
      address: href ?? (item.ref !== title ? item.ref : ""),
      external: href,
    },
  };
}
