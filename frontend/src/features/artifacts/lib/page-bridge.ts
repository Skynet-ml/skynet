/**
 * What a page that an agent drew can ask of the app: a menu for selected text, a larger view of
 * an image, and the app's own keys. The page is untrusted, so each message is checked here, and
 * the caller also checks that the user acts in the page.
 */
import { isMac } from "@/shared/hooks/use-is-mac";
import { commandOf, keysOf, sameKeys, type ActiveKeyRule } from "@/shared/lib/key-rules";
import { chatHref } from "@/shared/ui/agent/file-mentions";
import { isInlineImageSrc } from "@/shared/ui/agent/markdown-source";

const MAX_TEXT = 8000;
const MAX_NAME = 200;
const MAX_IMAGES = 100;

export type PageKey = Pick<
  KeyboardEvent,
  "key" | "code" | "metaKey" | "ctrlKey" | "shiftKey" | "altKey" | "repeat"
>;

export type PageAsk =
  | { kind: "selection"; text: string; left: number; right: number; top: number; bottom: number }
  | { kind: "no-selection"; scrolled: boolean }
  | { kind: "images"; images: Array<{ src: string; name: string }>; index: number }
  | { kind: "key"; press: PageKey };

const record = (value: unknown): Record<string, unknown> | null =>
  typeof value === "object" && value !== null ? (value as Record<string, unknown>) : null;

function readImage(value: unknown): { src: string; name: string } | null {
  const image = record(value);
  // An image from the web would tell its server that the user opened it, so only the page's own bytes show.
  if (typeof image?.src !== "string" || !isInlineImageSrc(image.src)) return null;
  return { src: image.src, name: typeof image.name === "string" ? image.name.slice(0, MAX_NAME) : "" };
}

/** Reads one message of a page; null for anything else. */
export function readPageAsk(data: unknown): PageAsk | null {
  const message = record(data);
  const params = record(message?.params);
  if (message?.jsonrpc !== "2.0" || !params) return null;
  if (message.method === "t3/notifications/selection") {
    const { text, left, right, top, bottom } = params;
    const at = [left, right, top, bottom];
    if (typeof text !== "string" || !at.every(Number.isFinite)) return null;
    if (!text.trim() || text.length > MAX_TEXT)
      return { kind: "no-selection", scrolled: params.scrolled === true };
    const [l, r, t, b] = at as number[];
    return { kind: "selection", text, left: l!, right: r!, top: t!, bottom: b! };
  }
  if (message.method === "t3/notifications/open-image") {
    const clicked = readImage(params);
    if (!clicked) return null;
    const listed = Array.isArray(params.images) ? params.images.slice(0, MAX_IMAGES).map(readImage) : [];
    const own = typeof params.index === "number" ? listed[params.index] : null;
    if (own?.src !== clicked.src) return { kind: "images", images: [clicked], index: 0 };
    const images = listed.filter((image) => image !== null);
    return { kind: "images", images, index: images.indexOf(own) };
  }
  if (message.method === "t3/notifications/keydown") {
    const { key, code, metaKey, ctrlKey, shiftKey, altKey, repeat } = params;
    if (typeof key !== "string" || typeof code !== "string") return null;
    const flags = { metaKey, ctrlKey, shiftKey, altKey, repeat };
    if (!Object.values(flags).every((flag) => typeof flag === "boolean")) return null;
    return { kind: "key", press: { key, code, ...(flags as Record<keyof typeof flags, boolean>) } };
  }
  return null;
}

// A page can fake a press while the user acts in it, so only commands that move around the app work.
const SAFE = /^(?:commandPalette\.toggle|thread\.(?:previous|next|jump\.[1-9])|sidebar\.toggle|terminal\.toggle)$/;

/** The keys of these commands while the user has no rules of their own. The browser owns Cmd/Ctrl+1-9. */
const fixedKeys = () => [
  "mod+k",
  "mod+b",
  "mod+shift+[",
  "mod+shift+]",
  ...(window.skynetDesktop ? Array.from({ length: 9 }, (_, at) => `mod+${at + 1}`) : []),
];

/** Whether a press in a page may go to the app. */
export function isPageShortcut(press: PageKey, rules: readonly ActiveKeyRule[] | null): boolean {
  if (!press.metaKey && !press.ctrlKey) return false;
  return rules ? SAFE.test(commandOf(press) ?? "") : fixedKeys().includes(keysOf(press) ?? "");
}

/** The message that tells a page which presses to give to the app. */
export function shortcutsMessage(rules: readonly ActiveKeyRule[] | null) {
  const keys = rules
    ? rules
        .filter((rule) => SAFE.test(rule.command) && rules.findLast((other) => sameKeys(other, rule)) === rule)
        .map((rule) => rule.key)
    : fixedKeys();
  const mac = isMac();
  const shortcuts = keys.flatMap((keysText) => {
    const parts = keysText.split("+");
    const has = (part: string) => parts.includes(part);
    const metaKey = has("meta") || (mac && has("mod"));
    const ctrlKey = has("ctrl") || (!mac && has("mod"));
    const key = parts.at(-1);
    return key && (metaKey || ctrlKey)
      ? [{ key, metaKey, ctrlKey, shiftKey: has("shift"), altKey: has("alt") }]
      : [];
  });
  return {
    jsonrpc: "2.0",
    method: "t3/notifications/shortcuts",
    params: { shortcuts, blocked: [] },
  } as const;
}

/** Tells the app about selected text. T3's engine adds the same report to a page only for its own app. */
const SELECTION_SCRIPT = `<script>(()=>{
if(window.parent===window)return;
let pending=false,shown=false;
const send=(text,rect,scrolled)=>{
shown=!!text||(shown&&!scrolled);
window.parent.postMessage({jsonrpc:"2.0",method:"t3/notifications/selection",params:{text,left:rect?.left??0,right:rect?.right??0,top:rect?.top??0,bottom:rect?.bottom??0,scrolled}},"*")};
const dismiss=(scrolled)=>{if(shown)send("",null,scrolled)};
const report=()=>{
pending=false;
const selection=document.getSelection(),active=document.activeElement;
const range=selection?.rangeCount&&!selection.isCollapsed?selection.getRangeAt(0):null;
const text=range&&!active?.matches("input,textarea")&&!active?.isContentEditable?selection.toString().trim().slice(0,${MAX_TEXT + 1}):"";
send(text,text?range.getBoundingClientRect():null,false)};
window.addEventListener("blur",()=>dismiss(false));
document.addEventListener("scroll",()=>dismiss(true),true);
window.addEventListener("keydown",(event)=>{if(event.key==="Escape"&&!event.isComposing)dismiss(false)},true);
document.addEventListener("selectionchange",()=>{if(!pending)requestAnimationFrame(report);pending=true});
})()</script>`;

export const withSelectionReport = (html: string) => html + SELECTION_SCRIPT;

/** The place in the app of a link to a chat, or null for any other link. */
export function chatLink(url: string): string | null {
  const link = URL.canParse(url) ? new URL(url) : null;
  if (link?.origin !== window.location.origin || link.pathname !== "/chat") return null;
  const chat = link.searchParams.get("chat");
  return chat ? chatHref(chat) : null;
}
