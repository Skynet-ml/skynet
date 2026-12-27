import * as React from "react";
import ReactMarkdown, { type Options } from "react-markdown";

/** One top-level block of a message, drawn. */
export interface MarkdownBlock {
  /** The block's tag name, or "text" for HTML that shows as text. */
  name: string;
  nodes: React.ReactNode[];
  /** The text that the positions in `nodes` count in. */
  source: string;
  /** While a fence streams at the end of `source`: where its code block ends at the least. */
  openFenceEnd: number | null;
}

/** An image of the message, with its place in the text of its parse. */
export interface PlacedImage {
  src: string;
  alt: string;
  at: number;
}

type MdNode = {
  type: string;
  position?: { start: { offset?: number }; end: { offset?: number } };
  children?: MdNode[];
};

type HastNode = {
  type: string;
  tagName?: string;
  value?: string;
  position?: { end: { offset?: number } };
  children?: HastNode[];
};

const isDefinition = (node: MdNode): boolean =>
  node.type === "definition" ||
  node.type === "footnoteDefinition" ||
  (node.children ?? []).some(isDefinition);

const startOf = (node: MdNode): number => node.position?.start.offset ?? 0;

const isFence = (text: string, node: MdNode): boolean =>
  node.type === "code" && /[`~]/.test(text[startOf(node)] ?? "");

/**
 * Whether the parser reads `node` the same without `before`. It does after a blank line, and
 * next to a block that ends with its own line. Else `before` can decide how it reads the line,
 * as "2." starts no list in a paragraph. Next to an indented code block, that also happens
 * across blank lines.
 */
function standsAlone(text: string, before: MdNode, node: MdNode): boolean {
  const closes = (n: MdNode) =>
    n.type === "heading" || n.type === "thematicBreak" || isFence(text, n);
  if ([before, node].some((n) => n.type === "code" && !isFence(text, n))) return false;
  if (closes(before) || closes(node)) return true;
  return /\n[ \t]*\r?\n/.test(text.slice(before.position?.end.offset, startOf(node)));
}

/** Cut the drawn children of a parse at the line breaks that react-markdown puts between blocks. */
function groupBlocks(children: React.ReactNode): Array<Pick<MarkdownBlock, "name" | "nodes">> {
  if (children === undefined) return [];
  const groups: Array<Pick<MarkdownBlock, "name" | "nodes">> = [];
  let group: React.ReactNode[] = [];
  let name = "text";
  for (const child of [children].flat()) {
    if (child === "\n") {
      groups.push({ name, nodes: group });
      group = [];
      name = "text";
    } else {
      // react-markdown's key is the tag name and a count from the start of this parse, such as "p-2".
      if (React.isValidElement(child) && name === "text")
        name = String(child.key).replace(/-\d+$/, "");
      group.push(
        React.isValidElement(child) ? React.cloneElement(child, { key: group.length }) : child,
      );
    }
  }
  groups.push({ name, nodes: group });
  return groups;
}

/**
 * Draw a message in blocks, and keep the blocks that more text cannot change.
 *
 * Markdown closes a block for good when a later block starts on a complete line. So when a
 * reply grows, only its last blocks parse again, and the result is the same as that of a
 * parse of the whole text.
 *
 * Args:
 *   options: The react-markdown options; `streaming` says if the text can still grow.
 *   images: The list that the rehype plugins add each image to, in order.
 *
 * Returns:
 *   A function that draws a text. It keeps the state of its last call. Its `openFence` is where
 *   the text's last fence starts, when that fence is not closed.
 */
export function markdownBlocks(
  options: (streaming: boolean) => Options,
  images: PlacedImage[],
): (source: string, streaming: boolean, openFence: number | null) => MarkdownBlock[] {
  let settledText = "";
  /** The settled blocks are right only for a text that starts with this. */
  let guard = "";
  let settled: MarkdownBlock[] = [];
  let settledImages = 0;
  const forget = () => {
    settledText = "";
    guard = "";
    settled = [];
    settledImages = 0;
  };

  return (source, streaming, openFence) => {
    /** Parse the text after the settled blocks. With `body`, it ends in an open fence whose code starts there. */
    const parse = (text: string, body?: number) => {
      images.length = settledImages;
      let nodes: MdNode[] = [];
      const { remarkPlugins, rehypePlugins, ...rest } = options(streaming);
      const readRoot = () => (tree: MdNode) => {
        nodes = tree.children ?? [];
      };
      const fillFence = () => (tree: HastNode) => {
        const pre = tree.children?.at(-1);
        if (!body || pre?.tagName !== "pre" || !pre.position) return;
        const value = text.slice(body).replace(/\r?\n$/, "");
        pre.children![0]!.children = value ? [{ type: "text", value: `${value}\n` }] : [];
        pre.position.end.offset = text.length;
      };
      const drawn = ReactMarkdown({
        ...rest,
        remarkPlugins: [...(remarkPlugins ?? []), readRoot],
        rehypePlugins: [...(rehypePlugins ?? []), fillFence],
        children: text.slice(0, body),
      });
      const openFenceEnd = openFence === null ? null : text.trimEnd().length;
      const children = (drawn.props as { children?: React.ReactNode }).children;
      return {
        text,
        nodes,
        blocks: groupBlocks(children).map((block) => ({ ...block, source: text, openFenceEnd })),
        // A link definition or a footnote can change any block before it.
        global: nodes.some(isDefinition),
      };
    };
    const parseTail = () => {
      // A slice keeps the whole reply in memory for as long as its block lives; this copy does not.
      const text = ` ${source.slice(settledText.length)}`.slice(1);
      const at = openFence === null ? -1 : openFence - settledText.length;
      const body = text.indexOf("\n", Math.max(at, 0)) + 1;
      // The code of an open fence can be long, and the parser copies it, but for these two characters.
      const copied = at >= 0 && body > 0 && !/\0|\r(?!\n)/.test(text.slice(at));
      if (copied && text[at] !== " ") {
        const tail = parse(text, body);
        const last = tail.nodes.at(-1);
        if (!tail.global && last && isFence(text, last) && startOf(last) === at) return tail;
      }
      return parse(text);
    };

    if (!source.startsWith(guard)) forget();
    let tail = parseTail();
    if (tail.global && settledText) {
      forget();
      tail = parseTail();
    }
    const blocks = [...settled, ...tail.blocks];
    const { text, nodes } = tail;
    if (tail.global || tail.blocks.length !== nodes.length || nodes.length < 2) return blocks;

    // The last line can still change the last block into a part of the block before it. Only a
    // fence ends for good before the next block starts.
    let done = isFence(text, nodes.at(-2)!) ? nodes.length - 1 : nodes.length - 2;
    while (done > 0 && !standsAlone(text, nodes[done - 1]!, nodes[done]!)) done -= 1;
    if (done === 0) return blocks;
    const start = startOf(nodes[done]!);
    const cut = text.lastIndexOf("\n", start - 1) + 1;
    if (cut === 0 || text.slice(cut, start).trim()) return blocks;
    // The parser drops a byte order mark at the start of a text.
    if (text[cut] === "\uFEFF") return blocks;
    // `openFenceEnd` does not count a last block of spaces only, so a fence before it still shows as open.
    if (!text.slice(start).trim()) return blocks;
    // A fence closes itself. Any other block is closed by the first line of the next block, and
    // an edit can turn that line into a part of the block before it.
    const lineEnd = done === nodes.length - 1 ? cut : text.indexOf("\n", start) + 1 || text.length;
    guard = source.slice(0, settledText.length + lineEnd);
    settledText = source.slice(0, settledText.length + cut);
    settled = blocks.slice(0, settled.length + done);
    while (images[settledImages] && images[settledImages]!.at < cut) settledImages += 1;
    return blocks;
  };
}
