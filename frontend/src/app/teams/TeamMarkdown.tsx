// A room line's Markdown: react-markdown + remark-gfm, the same pipeline and the same typography (chat-prose) as an answer in the chat, but
// without the chat's citation chips (they read the chat session, which a room does not have).  Links open only when they are http(s);
// remote images are not loaded (a room line must not make the browser call out).  Loaded lazily through TeamChat, so the chunk is
// fetched only when a room is opened.
import type { ComponentProps } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { safeHref } from "./team-chat-model.mjs";

const PLUGINS = [remarkGfm];

function Link({ node: _node, href, children }: ComponentProps<"a"> & { node?: unknown }) {
  const safe = safeHref(href);
  return safe ? <a href={safe} target="_blank" rel="noopener noreferrer nofollow">{children}</a> : <span>{children}</span>;
}

function Table({ node: _node, children }: ComponentProps<"table"> & { node?: unknown }) {
  return <div className="markdown-table-wrap max-w-full overflow-x-auto"><table>{children}</table></div>;
}

const COMPONENTS: Components = { a: Link, table: Table, img: () => null };

export function TeamMarkdown({ text }: { text: string }) {
  return <div data-testid="team-message-body" className="markdown-body chat-prose min-w-0 break-words text-small">
    <ReactMarkdown remarkPlugins={PLUGINS} components={COMPONENTS}>{text}</ReactMarkdown>
  </div>;
}

export default TeamMarkdown;
