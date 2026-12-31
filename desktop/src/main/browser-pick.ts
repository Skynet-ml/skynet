// Picking one element of a page, for a comment in the chat. The code runs in
// the agent's isolated world, so the page cannot read or change it.

/** What the user picked. Every text comes from the page, so the app treats it as data. */
export interface PickedElement {
  selector: string;
  tag: string;
  text: string;
  html: string;
  rect: { x: number; y: number; width: number; height: number };
}

/** End a pick that waits for the user. */
export const STOP_PICK = "globalThis.__skynetStopPick?.(); true";

/** Wait for the user's click on an element; Escape gives null. */
export const PICK = `new Promise((resolve) => {
  globalThis.__skynetStopPick?.();
  const host = document.createElement("div");
  host.style.cssText = "all:initial;position:fixed;inset:0;z-index:2147483647;pointer-events:none";
  const box = document.createElement("div");
  box.style.cssText = "position:fixed;border:2px solid #3b82f6;background:rgba(59,130,246,.15);display:none;box-sizing:border-box";
  host.attachShadow({ mode: "closed" }).append(box);
  document.documentElement.append(host);
  let target = null;
  const at = (event) => {
    let found = document.elementFromPoint(event.clientX, event.clientY);
    while (found?.shadowRoot) {
      const inner = found.shadowRoot.elementFromPoint(event.clientX, event.clientY);
      if (!inner || inner === found) break;
      found = inner;
    }
    return found;
  };
  const selector = (element) => {
    const parts = [];
    for (let node = element; node && node.nodeType === 1 && parts.length < 8; node = node.parentElement) {
      if (node.id) { parts.unshift("#" + CSS.escape(node.id)); break; }
      const same = node.parentElement ? [...node.parentElement.children].filter((other) => other.localName === node.localName) : [];
      parts.unshift(CSS.escape(node.localName) + (same.length > 1 ? ":nth-of-type(" + (same.indexOf(node) + 1) + ")" : ""));
    }
    return parts.join(" > ");
  };
  const hold = (event) => { event.preventDefault(); event.stopImmediatePropagation(); };
  const move = (event) => {
    target = at(event);
    const rect = target?.getBoundingClientRect();
    box.style.display = rect ? "block" : "none";
    if (rect) Object.assign(box.style, { left: rect.x + "px", top: rect.y + "px", width: rect.width + "px", height: rect.height + "px" });
  };
  const click = (event) => {
    hold(event);
    const element = at(event) ?? target;
    if (!element) return end(null);
    const rect = element.getBoundingClientRect();
    // The value of a field can be a secret, so only the tag of a field goes along.
    const field = element.matches("input,textarea,select");
    const copy = element.cloneNode(true);
    for (const input of [copy, ...copy.querySelectorAll("*")]) if (input.matches("input,textarea")) { input.removeAttribute("value"); input.textContent = ""; }
    end({
      selector: selector(element).slice(0, 500),
      tag: element.localName.slice(0, 64),
      text: field ? "" : (element.innerText ?? "").trim().slice(0, 1000),
      html: copy.outerHTML.slice(0, 2000),
      rect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
    });
  };
  const key = (event) => { hold(event); if (event.key === "Escape") end(null); };
  const held = ["pointerdown", "pointerup", "mousedown", "mouseup", "dblclick", "contextmenu", "touchstart", "touchend"];
  const end = (value) => {
    for (const name of held) removeEventListener(name, hold, true);
    removeEventListener("mousemove", move, true);
    removeEventListener("click", click, true);
    removeEventListener("keydown", key, true);
    host.remove();
    delete globalThis.__skynetStopPick;
    resolve(value);
  };
  globalThis.__skynetStopPick = () => end(null);
  for (const name of held) addEventListener(name, hold, true);
  addEventListener("mousemove", move, true);
  addEventListener("click", click, true);
  addEventListener("keydown", key, true);
})`;

/** Check the picked element, or null for a cancelled or broken pick. */
export function parsePicked(raw: unknown): PickedElement | null {
  if (typeof raw !== "object" || raw === null) return null;
  const { selector, tag, text, html, rect } = raw as Record<string, unknown>;
  const box = rect as Record<string, unknown> | undefined;
  const numbers = [box?.x, box?.y, box?.width, box?.height];
  if (![selector, tag, text, html].every((value) => typeof value === "string") || !numbers.every((value) => typeof value === "number" && Number.isFinite(value))) return null;
  const [x, y, width, height] = numbers as number[];
  return { selector: selector as string, tag: tag as string, text: text as string, html: html as string, rect: { x, y, width, height } };
}

/** The part of the element that the viewport shows, or null when none of it is on screen. */
export function visiblePart(rect: PickedElement["rect"], view: { width: number; height: number }): PickedElement["rect"] | null {
  const x = Math.max(0, Math.floor(rect.x));
  const y = Math.max(0, Math.floor(rect.y));
  const width = Math.min(view.width, Math.ceil(rect.x + rect.width)) - x;
  const height = Math.min(view.height, Math.ceil(rect.y + rect.height)) - y;
  return width >= 1 && height >= 1 ? { x, y, width, height } : null;
}
