// One document of the viewer, named by its path alone.
//
// Every path that opens the document panel of a chat screen parses the path
// here, and opens the panel with the answer:
//
//   the `artifact` fence of a reply   ArtifactCard.tsx
//   a document link in the text of a reply   Markdown.tsx
//   an item of a workspace   itemTarget.ts
//
// Nothing else decides: not the kind of the item, not the fence, and not the
// wording of the reply. The panel then reads the document itself from the
// viewer and shows its body (DocumentPanel.tsx), so a document of any kind
// opens the same way from each of the three.

/** One document of the documents store, as the chat points at it. */
export interface Artifact {
  /** The path in the store: `documents/<owner>/<slug>.md`, or `.html`. */
  path: string;
  slug: string;
  /**
   * The viewer's page for the document: a host-absolute path with no
   * extension. It is a page of the viewer, which the frame of the panel
   * loads, so it never goes through the router.
   */
  url: string;
}

// One path segment: a plain name, with no dot at its start and no `/`.
const NAME = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;

/**
 * The document a text names, or null when the text is not one
 * `documents/<owner>/<slug>` path.
 *
 * The text is a path of the store (`documents/alex/plan.md`) or an address of
 * the viewer (`/documents/alex/plan`), with or without a leading `/`, a
 * query, or a fragment. A real `.md` or `.html` extension stays in `path`; a
 * text with none gets `.md`, because the page and the JSON route of the
 * viewer carry no extension and the panel needs none. Anything else is null:
 * another root, a deeper path, a name with a space, or two paths at once.
 */
export function documentAt(text: string): Artifact | null {
  const one = text.trim();
  if (one === "" || /\s/.test(one)) return null;
  const address = (one.replace(/^\//, "").split("?")[0] ?? "").split("#")[0] ?? "";
  const parts = address.split("/");
  if (parts.length !== 3 || parts[0] !== "documents") return null;
  const owner = parts[1] as string;
  const file = parts[2] as string;
  const ext = /\.(md|html)$/.exec(file)?.[0] ?? "";
  const slug = ext === "" ? file : file.slice(0, -ext.length);
  if (!NAME.test(owner) || !NAME.test(slug)) return null;
  return {
    path: `documents/${owner}/${slug}${ext === "" ? ".md" : ext}`,
    slug,
    url: `/documents/${owner}/${slug}`,
  };
}
