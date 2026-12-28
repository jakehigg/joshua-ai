/**
 * The button that copies the source of a document or of an artifact, as the
 * file holds it, frontmatter included.
 *
 * It is one component for every view of a source: the head of the document
 * page, beside the title, and the bar of the frame of an HTML artifact, beside
 * the ⓘ. An artifact runs in a sandboxed frame with an opaque origin, which
 * has no clipboard, so the button of an artifact belongs to the page around
 * the frame, which holds the text already, and never inside the frame.
 *
 * `navigator.clipboard` is there on a secure page only, so a page served with
 * no TLS has none. The button then shows the source in a read-only text area,
 * selected, and a person copies it with the keyboard.
 *
 * After a copy the button says "Copied" for two seconds, as the copy button of
 * a code block and of a decision does.
 */

import { useEffect, useRef, useState } from "react";

/** How long the button says it copied. */
export const COPIED_MS = 2000;

/** The words on the button. */
export const COPY = "Copy source";
export const COPIED = "Copied";

export default function CopySource({ text, className }: { text: string; className?: string }) {
  const [copied, setCopied] = useState(false);
  const [shown, setShown] = useState(false);
  const area = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    if (!copied) {
      return undefined;
    }
    const timer = setTimeout(() => setCopied(false), COPIED_MS);
    return () => clearTimeout(timer);
  }, [copied]);

  // The text area arrives with the source selected, so the one keystroke of
  // the browser copies it.
  useEffect(() => {
    if (shown) {
      area.current?.select();
    }
  }, [shown]);

  function copy(): void {
    const board: Clipboard | undefined = navigator.clipboard;
    if (board === undefined) {
      setShown(true);
      return;
    }
    void board.writeText(text).catch(() => undefined);
    setCopied(true);
  }

  return (
    <>
      <button
        className={`j-btn sm j-copy-source${className === undefined ? "" : ` ${className}`}`}
        type="button"
        onClick={copy}
      >
        {copied ? COPIED : COPY}
      </button>
      {shown && (
        <textarea
          className="j-copy-area"
          ref={area}
          readOnly
          value={text}
          aria-label="The source, to copy"
          onFocus={(event) => event.currentTarget.select()}
        />
      )}
    </>
  );
}
