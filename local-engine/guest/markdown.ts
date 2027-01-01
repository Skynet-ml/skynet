/**
 * Shows the Markdown of an agent as elements. It knows the forms that agents use in a chat.
 * HTML in the text stays text, and a link opens only http, https and mailto.
 */
import { el } from "./dom.ts";

/**
 * The address of a link stands in `<...>`, or has no space and at most one level of brackets. The text comes from
 * others, so the two forms of an address share no first character: one reading of each text, and no slow search.
 */
const INLINE = /(`+)([^`]|[^`][\s\S]*?[^`])\1(?!`)|!?\[([^\]\n]*)\]\((?:<((?:\\.|[^<>\\\n])+)>|((?!<)(?:[^()\s]|\([^()\s]*\))+))(?:\s+"[^"]*")?\)|\*\*([\s\S]+?)\*\*|~~([\s\S]+?)~~|(?<![\w*])[*_](?=\S)([^*_\n]+?)(?<=\S)[*_](?![\w*])|(https?:\/\/(?:[^\s<>()]|\([^\s<>()]*\))*(?:[^\s<>().,;:!?'"]|\([^\s<>()]*\)))/g;
const ITEM = /^(\s*)([-*+]|(\d{1,9})[.)])\s+(.*)$/;
const TABLE_RULE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

const link = (href: string, ...children: ReadonlyArray<Node | string>) =>
  /^(https?:|mailto:)/i.test(href) ? el("a", { href, target: "_blank", rel: "noopener noreferrer" }, ...children) : el("span", { title: href }, ...children);

/** `image` gives the address of a picture on the computer of the owner. A picture on the web stays a link, so the page calls no other server. */
function inline(text: string, image: (path: string) => string): Array<Node | string> {
  const nodes: Array<Node | string> = [];
  let end = 0;
  for (const match of text.matchAll(INLINE)) {
    nodes.push(text.slice(end, match.index));
    end = match.index + match[0].length;
    const [all, , code, label, angled, plain, bold, strike, italic, address] = match;
    const target = angled?.replace(/\\([<>])/g, "$1") ?? plain;
    if (code !== undefined) nodes.push(el("code", {}, code));
    else if (target !== undefined && all.startsWith("!") && /^(\/|[a-z]:[\\/]|file:)/i.test(target)) nodes.push(el("img", { src: image(target), alt: label, loading: "lazy" }));
    else if (target !== undefined) nodes.push(link(target, ...inline(label || target, image)));
    else if (bold !== undefined) nodes.push(el("strong", {}, ...inline(bold, image)));
    else if (strike !== undefined) nodes.push(el("del", {}, ...inline(strike, image)));
    else if (italic !== undefined) nodes.push(el("em", {}, ...inline(italic, image)));
    else if (address !== undefined) nodes.push(link(address, address));
  }
  nodes.push(text.slice(end));
  return nodes.filter((node) => node !== "");
}

function unwrapped(node: Node): DocumentFragment {
  const children = document.createDocumentFragment();
  children.append(...node.childNodes);
  return children;
}

const cells = (line: string) => line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map((cell) => cell.trim().replaceAll("\\|", "|"));

export function markdown(text: string, image: (path: string) => string): DocumentFragment {
  const root = document.createDocumentFragment();
  const lines = text.replaceAll("\r\n", "\n").split("\n");
  const startsTable = (line: string, next?: string) => line.includes("|") && next !== undefined && TABLE_RULE.test(next);
  const startsBlock = (line: string, next?: string) =>
    /^\s*(```|~~~|#{1,6}\s|>|([-*_]\s*){3,}$)/.test(line) || ITEM.test(line) || startsTable(line, next);
  let at = 0;
  while (at < lines.length) {
    const line = lines[at]!;
    const fence = /^\s*(`{3,}|~{3,})/.exec(line)?.[1];
    const heading = /^\s*(#{1,6})\s+(.*?)\s*#*$/.exec(line);
    if (!line.trim()) {
      at += 1;
    } else if (fence) {
      const body: string[] = [];
      for (at += 1; at < lines.length && !lines[at]!.trim().startsWith(fence); at += 1) body.push(lines[at]!);
      at += 1;
      root.append(el("pre", { dir: "ltr" }, el("code", {}, body.join("\n"))));
    } else if (heading) {
      root.append(el(`h${Math.min(6, heading[1]!.length + 1)}` as "h2", { dir: "auto" }, ...inline(heading[2]!, image)));
      at += 1;
    } else if (/^\s*([-*_]\s*){3,}$/.test(line)) {
      root.append(el("hr"));
      at += 1;
    } else if (/^\s*>/.test(line)) {
      const body: string[] = [];
      for (; at < lines.length && /^\s*>/.test(lines[at]!); at += 1) body.push(lines[at]!.replace(/^\s*> ?/, ""));
      root.append(el("blockquote", { dir: "auto" }, markdown(body.join("\n"), image)));
    } else if (ITEM.test(line)) {
      const [, , , number] = ITEM.exec(line)!;
      const list = number ? el("ol", { start: Number(number), dir: "auto" }) : el("ul", { dir: "auto" });
      const margin = ITEM.exec(line)![1]!.length;
      while (at < lines.length) {
        const item = ITEM.exec(lines[at]!);
        if (!item || item[1]!.length > margin || Boolean(item[3]) !== Boolean(number)) break;
        const body = [item[4]!];
        for (at += 1; at < lines.length; at += 1) {
          const next = lines[at]!;
          const indented = /^\s*/.exec(next)![0].length > margin;
          if (!next.trim() ? !/^\s+\S/.test(lines[at + 1] ?? "") : !indented && (ITEM.test(next) || startsBlock(next) || !lines[at - 1]!.trim())) break;
          body.push(indented ? next.slice(Math.min(margin + 2, /^\s*/.exec(next)![0].length)) : next);
        }
        while (at < lines.length && !lines[at]!.trim() && ITEM.test(lines[at + 1] ?? "")) at += 1;
        const content = markdown(body.join("\n"), image);
        // A short item is one line, not a paragraph with its own margins.
        if (content.firstChild?.nodeName === "P") content.replaceChild(unwrapped(content.firstChild), content.firstChild);
        list.append(el("li", {}, content));
      }
      root.append(list);
    } else if (startsTable(line, lines[at + 1])) {
      const head = el("tr", {}, ...cells(line).map((cell) => el("th", { dir: "auto" }, ...inline(cell, image))));
      const body = el("tbody");
      for (at += 2; at < lines.length && lines[at]!.includes("|"); at += 1) body.append(el("tr", {}, ...cells(lines[at]!).map((cell) => el("td", { dir: "auto" }, ...inline(cell, image)))));
      root.append(el("div", { className: "table" }, el("table", {}, el("thead", {}, head), body)));
    } else {
      const body = [line];
      for (at += 1; at < lines.length && lines[at]!.trim() && !startsBlock(lines[at]!, lines[at + 1]); at += 1) body.push(lines[at]!);
      root.append(el("p", { dir: "auto" }, ...inline(body.join("\n"), image)));
    }
  }
  return root;
}
