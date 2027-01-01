/** Turns one item of the chat into elements. The guest only reads them. */
import { el } from "./dom.ts";
import { markdown } from "./markdown.ts";
import {
  GUEST_ATTACHMENT_ROUTE, GUEST_COMMAND_OUTPUT_ROUTE, GUEST_ITEM_ROUTE, GUEST_MEDIA_ROUTE, GUEST_RENDER_ROUTE, GUEST_SHARE_PARAM, HTML_RENDER_COLUMN_WIDTH, HTML_RENDER_CONTAIN_SCROLL_FRAGMENT,
  htmlRenderFitHeight, htmlRenderFromToolItem, htmlRenderHeightFollower, htmlRenderResult, htmlRenderThemeFragment, markdownDestinationHostPath, parseItem, parseOutputFrame, readHtmlRenderContentHeight,
  readHtmlRenderLinkRequest, sentMessageFromToolItem, type HtmlRenderReference, type HtmlRenderTheme, type OrchestrationV2TurnItem,
} from "./t3.ts";
import type { Texts } from "./texts.ts";

export interface RowContext {
  readonly shareId: string;
  readonly texts: Texts;
  /** Calls back when a closed stream can connect again. It never does after a refusal of T3. */
  readonly later: (connect: () => void) => void;
}
type File = { readonly id: string; readonly name: string; readonly mimeType: string };

const query = (shareId: string, name: string, value: string) => `?${GUEST_SHARE_PARAM}=${encodeURIComponent(shareId)}&${name}=${encodeURIComponent(value)}`;
const asText = (value: unknown) => (typeof value === "string" ? value : value === undefined || value === null ? "" : JSON.stringify(value, null, 2));

export function fileList(files: ReadonlyArray<File>, shareId: string): HTMLElement | null {
  if (!files.length) return null;
  return el("div", { className: "files" }, ...files.map((file) => {
    const href = GUEST_ATTACHMENT_ROUTE + query(shareId, "id", file.id);
    return el("a", { href, target: "_blank", rel: "noopener" }, file.mimeType.startsWith("image/") ? el("img", { src: href, alt: file.name, loading: "lazy" }) : file.name);
  }));
}

export const bubble = (author: string, text: string, own: boolean, ...more: ReadonlyArray<Node | string | null>) =>
  el("article", { className: own ? "bubble own" : "bubble" }, el("h3", { dir: "auto" }, author), text && el("p", { dir: "auto", className: "text" }, text), ...more);

const COLORS = ["background", "foreground", "card", "primary", "muted", "muted-foreground", "destructive", "border"];

/** The colours of this page, by the names that T3 gives to the pages of an agent. */
function renderTheme(): HtmlRenderTheme {
  const style = getComputedStyle(document.documentElement);
  const color = (name: string) => style.getPropertyValue(`--${name}`).trim();
  return {
    appearance: matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light",
    variables: { ...Object.fromEntries(COLORS.map((name) => [`--${name}`, color(name)])), "--card-foreground": color("foreground"), "--accent": color("primary"), "--font-sans": "system-ui, sans-serif" },
  };
}

/** A page that the agent made. T3 sends it with a sandbox policy, and the frame has its own, so it cannot use the guest's session. */
function visual(reference: HtmlRenderReference, itemId: string, shareId: string): HTMLElement {
  const frame = el("iframe", { title: reference.title, loading: "lazy" });
  frame.setAttribute("sandbox", "allow-scripts allow-forms allow-popups allow-downloads");
  frame.src = GUEST_RENDER_ROUTE + query(shareId, "item", itemId) + htmlRenderThemeFragment(renderTheme()) + HTML_RENDER_CONTAIN_SCROLL_FRAGMENT;
  let content: number | undefined;
  const resize = () => { frame.style.height = `${htmlRenderFitHeight(reference, frame.clientWidth || HTML_RENDER_COLUMN_WIDTH, content)}px`; };
  const follow = htmlRenderHeightFollower();
  const onMessage = (event: MessageEvent) => {
    if (event.source !== frame.contentWindow) return;
    const height = readHtmlRenderContentHeight(event.data);
    if (height !== undefined) return follow(height, frame.clientWidth, (next) => { content = next; resize(); });
    // Only a click of the reader opens a link. A page cannot open one alone.
    const link = readHtmlRenderLinkRequest(event.data);
    if (!link || document.activeElement !== frame || navigator.userActivation?.isActive === false) return;
    window.open(link.url, "_blank", "noopener,noreferrer");
    frame.contentWindow?.postMessage(htmlRenderResult(link.id), "*");
  };
  window.addEventListener("message", onMessage);
  frame.addEventListener("drop", () => window.removeEventListener("message", onMessage));
  frame.addEventListener("load", resize);
  resize();
  return frame;
}

/** The title and the text of a step that is not a message. */
function step(item: OrchestrationV2TurnItem, texts: Texts): { title: string; detail?: string; body?: string } {
  const title = item.title ?? "";
  switch (item.type) {
    case "reasoning": return { title: texts("guest_page.step.reasoning"), body: item.text };
    case "command_execution": {
      const output = item.output ?? "";
      const exit = item.exitCode ? `\n${texts("guest_page.step.exit", { code: item.exitCode })}` : "";
      return { title: texts("guest_page.step.command"), detail: item.description ?? item.input, body: `$ ${item.input}\n${output}${exit}` };
    }
    case "file_change": {
      const counts = item.additions === undefined ? "" : ` +${item.additions} -${item.deletions ?? 0}`;
      return { title: texts("guest_page.step.file"), detail: item.fileName + counts, body: item.diffStr ?? item.newStr ?? "" };
    }
    case "file_search": return { title: texts("guest_page.step.search"), detail: item.pattern ?? title, body: asText(item.results) };
    case "web_search": return { title: texts("guest_page.step.web"), detail: item.patterns?.join(", ") ?? title, body: asText(item.results) };
    case "todo_list": return { title: texts("guest_page.step.todo"), body: item.steps.map((entry) => `${entry.status === "completed" ? "✓" : "○"} ${entry.text}`).join("\n") };
    case "user_input_request": return { title: texts("guest_page.step.question"), body: item.questions.map((question) => question.question).join("\n") };
    case "approval_request": return { title: texts("guest_page.step.approval"), detail: item.prompt ?? item.reason ?? title };
    case "checkpoint": return { title: texts("guest_page.step.changed"), body: item.files.map((file) => file.path).join("\n") };
    case "subagent": return { title: texts("guest_page.step.agent"), detail: title, body: [item.prompt, item.result ?? item.progress ?? ""].filter(Boolean).join("\n\n") };
    case "compaction": return { title: texts("guest_page.step.compaction"), body: item.summary ?? "" };
    case "handoff": return { title: texts("guest_page.step.handoff"), body: item.summary ?? "" };
    case "error": return { title: texts("guest_page.step.error"), detail: item.failure.message };
    case "system_notice": case "run_interrupt_request": case "run_interrupt_result": return { title: item.message };
    case "dynamic_tool": return { title: texts("guest_page.step.tool"), detail: title || (item.toolName ?? ""), body: [asText(item.input), asText(item.output)].filter((text) => text && text !== "{}").join("\n\n") };
    default: return { title: title || texts("guest_page.step.other") };
  }
}

/** The chat leaves out a long output. The page asks for it when the guest opens the step. */
function longStep(itemId: string, head: ReadonlyArray<Node | string | undefined>, { shareId, texts }: RowContext): HTMLElement {
  const text = el("pre", { dir: "auto" });
  const details = el("details", { className: "step" }, el("summary", {}, ...head), text);
  let asked = false;
  details.addEventListener("toggle", async () => {
    if (!details.open || asked) return;
    asked = true;
    text.textContent = texts("guest_page.step.loading");
    const item = await fetch(GUEST_ITEM_ROUTE + query(shareId, "item", itemId)).then(async (response) => (response.ok ? parseItem(await response.json()) : null)).catch(() => null);
    asked = item !== null;
    text.textContent = item ? (step(item, texts).body ?? "") : texts("guest_page.step.no_output");
  });
  return details;
}

/** Tells a row that it leaves the page. A node gets no event of its own for that, and its stream would stay open. */
export const drop = (node: HTMLElement | null | undefined) => node?.dispatchEvent(new Event("drop"));

/** A command that still runs: its output comes live while the guest holds the step open. */
function liveStep(item: Extract<OrchestrationV2TurnItem, { type: "command_execution" }>, head: ReadonlyArray<Node | string | undefined>, { shareId, later }: RowContext): HTMLElement {
  const text = el("pre", { dir: "auto" }, `$ ${item.input}\n`);
  const details = el("details", { className: "step" }, el("summary", {}, ...head), text);
  let source: EventSource | null = null;
  const close = () => {
    source?.close();
    source = null;
  };
  const connect = () => {
    const stream = (source = new EventSource(GUEST_COMMAND_OUTPUT_ROUTE + query(shareId, "item", item.id)));
    let output = "";
    stream.addEventListener("message", (message) => {
      const frame = parseOutputFrame(message.data as string);
      if (frame?.running === false) stream.close();
      if (!frame) return;
      output = frame.kind === "append" ? output + frame.text : frame.text;
      text.textContent = `$ ${item.input}\n${output}`;
    });
    stream.addEventListener("error", () => {
      // As for the stream of the page: the browser connects again alone, but not after an error page of the tunnel.
      if (stream.readyState === EventSource.CLOSED) later(() => { if (source === stream) connect(); });
    });
  };
  details.addEventListener("drop", close);
  details.addEventListener("toggle", () => {
    close();
    // The event comes late, so the row can be gone.
    if (details.open && details.isConnected) connect();
  });
  return details;
}

export function row(item: OrchestrationV2TurnItem, context: RowContext): HTMLElement | null {
  const { shareId, texts } = context;
  // The server compares this path with the one that the same function of T3 reads from the reply.
  const image = (path: string) => GUEST_MEDIA_ROUTE + query(shareId, "path", markdownDestinationHostPath(path) ?? path);
  const prose = (text: string, files: ReadonlyArray<File> = []) => (text || files.length ? el("article", { className: "agent" }, markdown(text, image), fileList(files, shareId)) : null);
  if (item.type === "user_message") {
    const guest = item.context?.guest;
    return bubble(guest?.name ?? texts("guest_page.owner"), item.text, Boolean(guest), fileList(item.attachments, shareId));
  }
  if (item.type === "assistant_message") return prose(item.text, item.attachments);
  if (item.type === "proposed_plan") return prose(item.markdown);
  if (item.type === "dynamic_tool") {
    const reference = htmlRenderFromToolItem(item);
    if (reference) return visual(reference, item.id, shareId);
    const sent = sentMessageFromToolItem(item);
    if (sent !== undefined) return prose(sent);
  }
  const { title, detail, body } = step(item, texts);
  const head = [el("span", { dir: "auto" }, title), detail && el("bdi", {}, detail)];
  if (item.type === "command_execution" && item.status === "running") return liveStep(item, head, context);
  if ("outputOmitted" in item && item.outputOmitted) return longStep(item.id, head, context);
  return body?.trim() ? el("details", { className: "step" }, el("summary", {}, ...head), el("pre", { dir: "auto" }, body)) : el("p", { className: "step" }, ...head);
}
