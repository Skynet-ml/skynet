import * as React from "react";

import type { Icon } from "@/shared/ui/icons";

/** How a tool shows in a line of text. */
export interface ToolNameLook {
  title: string;
  icon: Icon;
}

/** The look of an exact tool name, or null for any other word. `marked` says the text has it as inline code. */
export type ToolNameLookup = (name: string, marked: boolean) => ToolNameLook | null;

/** The chat's tools. A chat provides it, as the tool table belongs to the agent panel; elsewhere names stay text. */
export const ToolNamesContext = React.createContext<ToolNameLookup | null>(null);

interface TextPiece {
  text: string;
  tool: boolean;
}

// A whole word that is no part of a path, a URL, a call or a longer identifier. A hyphen
// after a Hebrew letter is a prefix ("ב-read_file"), so only one after a Latin word blocks.
const WORD = /(?<![\w$@#./\\:~]|[A-Za-z0-9]-|--)[A-Za-z]\w*(?:-\w+)*(?![\w/\\(=]|[.:-]\w)/g;

/**
 * Find the tool names in a run of plain text.
 *
 * Args:
 *   text: The text, with no code in it.
 *   lookup: The chat's tools.
 *   open: More text can still follow, so a name at the very end may be half of a longer one.
 *
 * Returns:
 *   The text in order, cut into plain pieces and tool names.
 */
export function splitToolNames(text: string, lookup: ToolNameLookup, open = false): TextPiece[] {
  const out: TextPiece[] = [];
  let last = 0;
  for (const m of text.matchAll(WORD)) {
    const end = m.index + m[0].length;
    if ((open && end === text.length) || !lookup(m[0], false)) continue;
    if (m.index > last) out.push({ text: text.slice(last, m.index), tool: false });
    out.push({ text: m[0], tool: true });
    last = end;
  }
  if (last < text.length) out.push({ text: text.slice(last), tool: false });
  return out;
}

/** A tool named in the agent's text: its icon and readable name. A copy gives the original name. */
export function ToolNameToken({ name }: { name: string }) {
  const look = React.useContext(ToolNamesContext)?.(name, true);
  if (!look) return <>{name}</>;
  const ToolIcon = look.icon;
  return (
    <span
      data-tool-name={name}
      title={name}
      // Isolated, so two names in a row keep their order when their language runs against the line.
      className="whitespace-nowrap rounded-[4px] bg-foreground/[0.07] px-1 py-px [unicode-bidi:isolate]"
    >
      <ToolIcon aria-hidden className="me-1 inline size-[1em] align-[-0.125em]" />
      <bdi className="select-none">{look.title}</bdi>
      <span aria-hidden className="text-[length:0px]">
        {name}
      </span>
    </span>
  );
}

/** The live thinking line, which is plain text with its code ticks, with each tool name drawn. */
export function LiveToolText({ text }: { text: string }) {
  const lookup = React.useContext(ToolNamesContext);
  const parts = text.split(/`([^`]+)`/);
  return parts.map((part, i) => {
    if (i % 2 === 1) return lookup?.(part, true) ? <ToolNameToken key={i} name={part} /> : part;
    const plain = part.replaceAll("`", "");
    if (!lookup) return plain;
    return splitToolNames(plain, lookup, i === parts.length - 1).map((piece, j) =>
      piece.tool ? <ToolNameToken key={`${i}:${j}`} name={piece.text} /> : piece.text,
    );
  });
}
