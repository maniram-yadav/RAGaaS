import { memo } from "react";
import ReactMarkdown, { type Components, type Options } from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import remarkGfm from "remark-gfm";

import "highlight.js/styles/github.css";
import "./markdown.css";

const COMPONENTS: Components = {
  a: ({ href, title, children }) => (
    <a href={href} title={title} target="_blank" rel="noopener noreferrer nofollow">
      {children}
    </a>
  ),
  // Loading an image would let a manipulated answer send data to any server through its URL.
  img: ({ alt }) => <>{alt}</>,
  table: ({ children }) => (
    <div className="overflow-x-auto">
      <table>{children}</table>
    </div>
  ),
};
/** Results can have 100 rows and many columns, so they scroll in a box, also by keyboard. */
const SPREADSHEET_COMPONENTS: Components = {
  ...COMPONENTS,
  table: ({ children }) => (
    <div role="group" aria-label="Spreadsheet result" tabIndex={0} className="spreadsheet-result">
      <table>{children}</table>
    </div>
  ),
};
const REMARK_PLUGINS: Options["remarkPlugins"] = [remarkGfm];
const REHYPE_PLUGINS: Options["rehypePlugins"] = [rehypeHighlight];

/**
 * Renders model output, which is untrusted: it can repeat text from any
 * document. Raw HTML stays disabled (never add `rehype-raw`), and
 * `react-markdown` drops `javascript:` and similar URLs itself.
 */
export const Markdown = memo(function Markdown({
  children,
  spreadsheet = false,
}: {
  children: string;
  /** Whether the text is an answer from a spreadsheet. */
  spreadsheet?: boolean;
}) {
  return (
    <div className="markdown">
      <ReactMarkdown
        components={spreadsheet ? SPREADSHEET_COMPONENTS : COMPONENTS}
        remarkPlugins={REMARK_PLUGINS}
        rehypePlugins={REHYPE_PLUGINS}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
});
