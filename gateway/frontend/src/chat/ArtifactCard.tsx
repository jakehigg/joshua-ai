// The document a turn wrote, as a card under the answer.
//
// A turn that creates or changes a document ends with one fenced block whose
// info string is `artifact`, holding the document path alone, on one line,
// in the form `documents/<owner>/<slug>.md`, or `.html` for an HTML
// artifact. The real extension stays in the path; the viewer's page and JSON
// route have no extension (`/documents/<owner>/<slug>`) for both. Message.tsx takes that block
// out of the printed answer (blocks.ts) and hands the content
// here. The card shows the document's title, the path, and Open. The title
// comes from the viewer's own JSON route for the document
// (`getDocumentMeta`); while it is unknown, and when the call fails or 404s,
// the card shows the slug, exactly as it did before the title was read.
//
// Open shows the document in the panel of the chat screen
// (DocumentPanel.tsx), which reads the document at the path of the card and
// shows its body. The kind of the document changes nothing here: the path is
// all the card gives the panel (document.ts). The
// button is pressed while the panel shows this document, and closes it
// again. Outside a chat screen there is no panel, and Open opens nothing.
//
// A content that is not a path of that form shows one plain line instead of
// a card, so a card is never half built.

import { useMemo } from "react";
import { useDocumentPanel } from "./DocumentPanel";
import { documentAt } from "./document";
import { useTitle } from "./useTitle";

export const MISSING_LINE = "Joshua pointed at a document that is not there";

export function ArtifactCard({ content }: { content: string }) {
  const artifact = useMemo(() => documentAt(content), [content]);
  const title = useTitle(artifact?.url);
  const panel = useDocumentPanel();
  if (!artifact) return <p className="artifact-missing">{MISSING_LINE}</p>;
  const open = panel.shown?.url === artifact.url;
  return (
    <div className="artifact-card">
      <span className="artifact-icon" aria-hidden="true">
        📄
      </span>
      <span className="artifact-text">
        {/* The first line is the title once it is known, the slug until
            then; the path stays the second line either way. */}
        <span className="artifact-slug">{title ?? artifact.slug}</span>
        <span className="artifact-path">{artifact.path}</span>
      </span>
      <button
        type="button"
        className="artifact-open"
        aria-pressed={open}
        onClick={() => (open ? panel.close() : panel.show(artifact))}
      >
        Open
      </button>
    </div>
  );
}
