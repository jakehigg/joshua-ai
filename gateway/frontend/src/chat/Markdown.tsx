// Joshua's messages as Markdown: GFM (tables, task lists, strikethrough,
// autolinks), sanitized, then highlighted.
//
// A link of an answer that names a document of the viewer opens the document
// panel of the chat screen, by the path of the link alone (document.ts,
// DocumentPanel.tsx), so a reference in the text of a reply opens the body of
// the document the way the card of the `artifact` fence and an item of the
// workspace do. The link keeps the address of the document page, so a
// middle click, a modified click and the context menu still open the page
// itself, and outside a chat screen, where there is no panel, the link is a
// plain link. Every other link opens in a new tab.
//
// rehype-sanitize runs first, with the default (GitHub) schema. It keeps a
// `language-*` class on `code` and removes every script, event handler, and
// unsafe URL. rehype-highlight runs on the clean tree; its `hljs` spans come
// from the code text, so they need no second sanitize. Raw HTML in the
// Markdown is not rendered at all (there is no rehype-raw). A fenced block
// whose info string is `speech` (the spoken version) or `artifact` (the path
// of a document the turn wrote) renders as nothing; Message.tsx shows each
// of them in its own way.

import {
  memo,
  useMemo,
  useRef,
  useState,
  type ComponentPropsWithoutRef,
  type MouseEvent as ReactMouseEvent,
} from "react";
import ReactMarkdown, { type Components, type ExtraProps, type Options } from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";
import { ARTIFACT_INFO, SPEECH_INFO } from "./blocks";
import { documentAt } from "./document";
import { useDocumentPanel } from "./DocumentPanel";

const remarkPlugins = [remarkGfm];
const rehypePlugins: Options["rehypePlugins"] = [rehypeSanitize, [rehypeHighlight, { detect: false }]];

function CodeBlock(props: ComponentPropsWithoutRef<"pre">) {
  const ref = useRef<HTMLPreElement>(null);
  const [copied, setCopied] = useState(false);
  const copy = () => {
    const text = ref.current?.textContent ?? "";
    try {
      void navigator.clipboard
        ?.writeText(text)
        .then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        })
        .catch(() => undefined);
    } catch {
      // No clipboard in this context (plain HTTP, old browser): do nothing.
    }
  };
  return (
    <div className="code-block j-code-block">
      <button type="button" className="copy" onClick={copy} aria-label="Copy code">
        {copied ? "Copied" : "Copy"}
      </button>
      <pre ref={ref} {...props} />
    </div>
  );
}

const HIDDEN_CLASSES = [`language-${SPEECH_INFO}`, `language-${ARTIFACT_INFO}`];

// True for a `pre` whose code is a block that is not printed: a `speech` or
// an `artifact` block (class `language-speech` or `language-artifact`).
function isHiddenBlock(node: ExtraProps["node"]): boolean {
  const code = node?.children.find((c) => c.type === "element" && c.tagName === "code");
  if (!code || code.type !== "element") return false;
  const cls = code.properties.className;
  const names = Array.isArray(cls) ? cls.map(String) : String(cls ?? "").split(" ");
  return names.some((n) => HIDDEN_CLASSES.includes(n.toLowerCase()));
}

/**
 * One link of an answer. A link to a document of the viewer opens the panel
 * of the chat screen instead of a tab; a click with a modifier key, and a
 * click of any button but the first, stay with the browser.
 */
function AnswerLink({ href, ...props }: ComponentPropsWithoutRef<"a">) {
  const panel = useDocumentPanel();
  const artifact = useMemo(() => documentAt(href ?? ""), [href]);
  if (!artifact || !panel.live) {
    return <a href={href} {...props} target="_blank" rel="noopener noreferrer" />;
  }
  const onClick = (event: ReactMouseEvent<HTMLAnchorElement>) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    event.preventDefault();
    panel.show(artifact);
  };
  return <a href={artifact.url} {...props} className="doc-link" onClick={onClick} />;
}

const components: Components = {
  a: ({ node: _node, ...props }) => <AnswerLink {...props} />,
  pre: ({ node, ...props }) => (isHiddenBlock(node) ? null : <CodeBlock {...props} />),
  table: ({ node: _node, ...props }) => (
    <div className="table-wrap">
      <table {...props} />
    </div>
  ),
};

export const Markdown = memo(function Markdown({ text }: { text: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={remarkPlugins}
        rehypePlugins={rehypePlugins}
        components={components}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
});
