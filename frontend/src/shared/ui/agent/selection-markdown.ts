/** Turns selected chat text back into the Markdown it was drawn from. */

const SKIP = "button, svg, style, script, textarea, input, [aria-hidden=true], .sr-only";
const BLOCKS =
  "address, article, blockquote, details, div, figure, h1, h2, h3, h4, h5, h6, hr, li, ol, p, pre, section, summary, table, ul";
/** Parents that give a lone child its meaning: a row is no table without its table. */
const HOLDERS = "ul, ol, table, thead, tbody, tr, .md-code";

const isElement = (node: Node | null | undefined): node is Element => node?.nodeType === 1;
const elementOf = (node: Node): Element | null => (isElement(node) ? node : node.parentElement);

/** A backtick run longer than each one in `text`, so the text cannot close it. */
const ticks = (text: string, least: number) =>
  "`".repeat(Math.max(least, ...[...text.matchAll(/`+/g)].map((run) => run[0].length + 1)));

/** Put a mark around the words of `text`, not around the spaces beside them. */
function marked(text: string, mark: string): string {
  const [, before = "", words = "", after = ""] = /^(\s*)([\s\S]*?)(\s*)$/.exec(text) ?? [];
  return words ? before + mark + words + mark + after : text;
}

const texOf = (el: Element) => {
  const tex = el.querySelector("annotation")?.textContent?.trim();
  // A selection that starts inside a formula has only a part of what was drawn.
  return tex || (el.querySelector(".katex-html") ?? el).textContent?.trim() || "";
};

function inline(node: Node): string {
  if (node.nodeType === 3) return (node.textContent ?? "").replace(/[ \t]+/g, " ");
  if (!isElement(node)) return "";
  if (node.matches(".katex")) return marked(texOf(node), "$");
  if (node.matches(SKIP)) return "";
  const text = () => [...node.childNodes].map(inline).join("");
  switch (node.tagName) {
    case "BR":
      return "\n";
    case "STRONG":
    case "B":
      return marked(text(), "**");
    case "EM":
    case "I":
      return marked(text(), "*");
    case "DEL":
    case "S":
      return marked(text(), "~~");
    case "CODE": {
      const code = node.textContent ?? "";
      if (!code) return "";
      const fence = ticks(code, 1);
      const pad = /^`|`$/.test(code) ? " " : "";
      return fence + pad + code + pad + fence;
    }
    case "IMG": {
      const alt = node.getAttribute("alt") ?? "";
      const src = node.getAttribute("src") ?? "";
      return !src || /^(data|blob):/i.test(src) ? alt : `![${alt}](${address(src)})`;
    }
    case "A": {
      const words = text();
      const href = node.getAttribute("href");
      if (!words.trim() || !href || href.startsWith("#")) return words;
      return href === words || href === `mailto:${words}` ? words : `[${words}](${address(href)})`;
    }
    default:
      return text();
  }
}

const address = (url: string) => (/[\s()]/.test(url) ? `<${url}>` : url);
const oneLine = (text: string) => text.replace(/\s*\n\s*/g, " ").trim();

function list(el: Element): string {
  const items = [...el.children].filter((child) => child.tagName === "LI");
  const ordered = el.tagName === "OL";
  const loose = items.some((item) => [...item.children].some((child) => child.tagName === "P"));
  let place = ordered ? (el as HTMLOListElement).start : 0;
  const lines: string[] = [];
  for (const item of items) {
    const marker = ordered ? `${place++}. ` : "- ";
    const box = item.querySelector<HTMLInputElement>(
      ":scope > input[type=checkbox], :scope > p > input[type=checkbox]",
    );
    const text = blocks(item).join(loose ? "\n\n" : "\n");
    if (!text && !box) continue;
    const body = (box ? `[${box.checked ? "x" : " "}] ` : "") + text;
    lines.push(marker + body.replace(/\n(?=[^\n])/g, `\n${" ".repeat(marker.length)}`));
  }
  return lines.join(loose ? "\n\n" : "\n");
}

function table(el: Element): string {
  const rows = [...el.querySelectorAll("tr")].map((row) =>
    [...row.children].map((cell) => ({
      text: oneLine([...cell.childNodes].map(inline).join("")).replace(/\|/g, "\\|"),
      align: (cell as HTMLElement).style.textAlign || cell.getAttribute("align"),
      head: cell.tagName === "TH",
    })),
  );
  const width = Math.max(0, ...rows.map((row) => row.length));
  const first = rows[0];
  if (!first || !width) return "";
  const empty = { text: "", align: null, head: false };
  // A selection that starts in the middle of a row has no cells before that place.
  while (first.length < width) first.unshift(empty);
  // Markdown needs a header, but a selected body row is not one.
  if (!first.some((cell) => cell.head)) rows.unshift(Array(width).fill(empty));
  const line = (cells: string[]) => `| ${cells.join(" | ")} |`;
  const [head, ...body] = rows.map((row) =>
    line(Array.from({ length: width }, (_, i) => row[i]?.text ?? "")),
  );
  const rule = Array.from({ length: width }, (_, i) => {
    const align = rows.map((row) => row[i]?.align).find(Boolean);
    return align === "center" ? ":---:" : align === "right" ? "---:" : align === "left" ? ":---" : "---";
  });
  return [head, line(rule), ...body].join("\n");
}

function block(el: Element): string[] {
  if (el.matches(".md-math")) {
    const tex = texOf(el);
    return tex ? [`$$\n${tex}\n$$`] : [];
  }
  const heading = /^H([1-6])$/.exec(el.tagName);
  if (heading) {
    const text = oneLine([...el.childNodes].map(inline).join(""));
    return text ? [`${"#".repeat(Number(heading[1]))} ${text}`] : [];
  }
  switch (el.tagName) {
    case "HR":
      return ["---"];
    case "PRE": {
      const code = (el.textContent ?? "").replace(/\n$/, "");
      const fence = ticks(code, 3);
      const language = el.closest<HTMLElement>("[data-language]")?.dataset.language ?? "";
      return code ? [`${fence}${language}\n${code}\n${fence}`] : [];
    }
    case "UL":
    case "OL":
      return [list(el)];
    case "TABLE":
      return [table(el)];
    case "BLOCKQUOTE": {
      const text = blocks(el).join("\n\n");
      return text ? [quoteMarkdown(text)] : [];
    }
    default: {
      // The language name over a code block is not a part of its code.
      const code = el.matches(".md-code") ? el.querySelector("pre") : null;
      return code ? block(code) : blocks(el);
    }
  }
}

function blocks(parent: Node): string[] {
  const out: string[] = [];
  let run = "";
  const flush = () => {
    out.push(run.replace(/ *\n */g, "\n").trim());
    run = "";
  };
  for (const node of parent.childNodes) {
    if (isElement(node) && !node.matches(SKIP) && !node.matches(".katex")) {
      if (node.matches(BLOCKS) || node.querySelector(BLOCKS)) {
        flush();
        out.push(...block(node));
        continue;
      }
    }
    run += inline(node);
  }
  flush();
  return out.filter(Boolean);
}

/** `text` as a Markdown quote. */
export const quoteMarkdown = (text: string) =>
  text.replace(/^/gm, "> ").replace(/^> $/gm, ">");

/** The first number that a list keeps when the selection starts after its first item. */
function keepListStarts(range: Range, top: Element, copy: Node) {
  const starts: number[] = [];
  let item: Element | null = null;
  for (let el = elementOf(range.startContainer); el && top.contains(el); el = el.parentElement) {
    if (el.tagName === "LI") item = el;
    if (el.tagName !== "OL") continue;
    const before = item ? [...el.children].filter((li) => li.tagName === "LI").indexOf(item) : 0;
    starts.unshift((el as HTMLOListElement).start + Math.max(0, before));
  }
  for (let node: Node | null = copy; node && starts.length; node = node.firstChild)
    if (isElement(node) && node.tagName === "OL") (node as HTMLOListElement).start = starts.shift()!;
}

/** The selected content, inside copies of the list or table that it is a part of. */
function selected(range: Range): Node {
  let copy: Node = range.cloneContents();
  let top = elementOf(range.commonAncestorContainer);
  const inner = top;
  for (let el = top; el?.matches(HOLDERS); el = el.parentElement) {
    const holder = el.cloneNode(false);
    holder.appendChild(copy);
    copy = holder;
    top = el;
  }
  if (inner && top) keepListStarts(range, top, copy);
  if (!isElement(copy)) return copy;
  const root = document.createDocumentFragment();
  root.appendChild(copy);
  return root;
}

/** The selection as Markdown; as plain text when it is all inside one piece of code or one formula. */
export function rangeMarkdown(range: Range): string {
  const inside = elementOf(range.commonAncestorContainer);
  const text = inside?.closest("pre, code, .katex")
    ? range.toString()
    : blocks(selected(range)).join("\n\n");
  // Marks that the app hides in stored text.
  return text.replace(/[\u2063\u2064]/g, "");
}

// The attributes copied HTML keeps; the app's classes and data attributes stay behind.
const COPY_ATTRS: Record<string, string[]> = {
  A: ["href", "title"],
  IMG: ["src", "alt", "title", "width", "height"],
  OL: ["start"],
  TD: ["align", "colspan", "rowspan"],
  TH: ["align", "colspan", "rowspan"],
};

/** Take the app's own attributes off copied HTML. */
export function cleanCopy(elements: Iterable<Element>): void {
  for (const el of elements) {
    const keep = COPY_ATTRS[el.tagName] ?? [];
    // The renderer writes a column's alignment as a style; pasted HTML reads `align`.
    const align = (el as HTMLElement).style?.textAlign;
    for (const name of el.getAttributeNames()) if (!keep.includes(name)) el.removeAttribute(name);
    if (align && keep.includes("align")) el.setAttribute("align", align);
  }
}

function rangeHtml(range: Range): string {
  const holder = document.createElement("div");
  holder.appendChild(selected(range));
  for (const math of holder.querySelectorAll(".katex")) math.replaceWith(texOf(math));
  for (const code of holder.querySelectorAll(".md-code"))
    code.replaceWith(code.querySelector("pre") ?? code);
  for (const el of holder.querySelectorAll(SKIP)) el.remove();
  cleanCopy(holder.querySelectorAll("*"));
  return holder.innerHTML;
}

/** Copy chat text as Markdown, with HTML for rich editors. Other text copies as the browser does it. */
export function copyAsMarkdown(event: ClipboardEvent): void {
  const target = event.target;
  if (event.defaultPrevented || !event.clipboardData || !isElement(target as Node)) return;
  if ((target as Element).closest("input, textarea, [contenteditable=true]")) return;
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed) return;
  const ranges = Array.from({ length: selection.rangeCount }, (_, i) => selection.getRangeAt(i));
  const drawn = ranges.some(
    (range) =>
      elementOf(range.commonAncestorContainer)?.closest(".md-root") ||
      range.cloneContents().querySelector(".md-root"),
  );
  if (!drawn) return;
  const markdown = ranges.map(rangeMarkdown).filter(Boolean).join("\n\n");
  if (!markdown) return;
  event.clipboardData.setData("text/plain", markdown);
  event.clipboardData.setData("text/html", ranges.map(rangeHtml).join(""));
  event.preventDefault();
}
