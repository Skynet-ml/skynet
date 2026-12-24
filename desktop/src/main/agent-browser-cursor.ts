import type { PageTab } from "./agent-browser";

// The agent's cursor in its browser. The page is a native view over the web
// app, and an input event from CDP moves no visible pointer, so the picture is
// drawn inside the page: from the agent's isolated world, in a closed shadow
// root outside <body>. The page tree and the page text start at <body>, so
// they never see it. It is only a picture: no failure here reaches a tool call.

/** Where the cursor goes: a viewport point, an element of the page script, or the field that has the focus. */
export type CursorTarget = { x: number; y: number } | { ref: string } | "focus";

/** The longest wait for the page to answer, so a page that hangs does not hold back the action. */
const ANSWER_MS = 100;
/** The longest wait for a frame without the cursor before a screenshot. */
const HIDE_MS = 200;
const MAX_GLIDE_MS = 250;

// The styles go through the CSSOM and the nodes through createElement: a strict page CSP blocks <style> and innerHTML.
export const CURSOR_SCRIPT = String.raw`(() => {
  if (globalThis.__skynetCursor) return;
  const SVG = "http://www.w3.org/2000/svg";
  let host = null;
  let box = null;
  let arrow = null;
  let ring = null;
  let at = null;
  let leaving = null;
  let covers = 0;
  const still = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  const place = (p) => "translate(" + p.x + "px, " + p.y + "px)";

  function build() {
    host = document.createElement("div");
    host.setAttribute("aria-hidden", "true");
    // An inline "important" wins over every rule of the page.
    for (const [name, value] of [["all", "initial"], ["display", "block"], ["position", "fixed"], ["width", "0"], ["height", "0"], ["pointer-events", "none"]]) {
      host.style.setProperty(name, value, "important");
    }
    // The popover is inside the shadow root, so page rules for ::backdrop do not reach it.
    box = document.createElement("div");
    box.popover = "manual";
    box.style.all = "initial";
    Object.assign(box.style, { display: "block", position: "fixed", left: "0", top: "0", width: "0", height: "0", overflow: "visible", pointerEvents: "none" });
    ring = document.createElement("div");
    Object.assign(ring.style, { position: "absolute", left: "-16px", top: "-16px", width: "32px", height: "32px", boxSizing: "border-box",
      borderRadius: "50%", border: "2px solid #ec4d36", background: "rgba(236, 77, 54, 0.25)", boxShadow: "0 0 0 1px rgba(255, 255, 255, 0.7)", opacity: "0" });
    arrow = document.createElementNS(SVG, "svg");
    arrow.setAttribute("viewBox", "0 0 24 24");
    // The tip of the arrow is at (4, 4) in the view box, and it is the point that the agent clicks.
    Object.assign(arrow.style, { position: "absolute", left: "-4px", top: "-4px", width: "24px", height: "24px", overflow: "visible",
      transformOrigin: "4px 4px", filter: "drop-shadow(0 1px 2px rgba(0, 0, 0, 0.45))" });
    const path = document.createElementNS(SVG, "path");
    path.setAttribute("d", "M4 4l7.07 17 2.51-7.39L21 11.07z");
    Object.assign(path.style, { fill: "#ec4d36", stroke: "#fff", strokeWidth: "2.5px", strokeLinejoin: "round", paintOrder: "stroke" });
    arrow.append(path);
    box.append(ring, arrow);
    host.attachShadow({ mode: "closed" }).append(box);
  }

  function remove() {
    clearTimeout(leaving);
    leaving = null;
    host?.remove();
  }

  // The visible middle of an element, or null when no part of it is in view.
  function middle(el) {
    const r = el.getBoundingClientRect();
    const left = Math.max(r.left, 0), right = Math.min(r.right, innerWidth), top = Math.max(r.top, 0), bottom = Math.min(r.bottom, innerHeight);
    if (right <= left || bottom <= top) return null;
    // A cursor that is on the element already stays where it is.
    if (at && host?.isConnected && at.x >= left && at.x <= right && at.y >= top && at.y <= bottom) return at;
    return { x: (left + right) / 2, y: (top + bottom) / 2 };
  }

  function find(target) {
    if (target === "focus") {
      let el = document.activeElement;
      while (el?.shadowRoot?.activeElement) el = el.shadowRoot.activeElement;
      return el && el !== document.body && el !== document.documentElement ? middle(el) : null;
    }
    if (!target.ref) return target;
    const point = globalThis.__skynetPage?.point(target.ref);
    return point && !point.error ? point : null;
  }

  // A page that comes back from the back/forward cache must not show an old cursor.
  addEventListener("pagehide", remove);

  globalThis.__skynetCursor = {
    move(target, last) {
      const to = find(target);
      if (!to) return null;
      if (!host) build();
      const fresh = !host.isConnected;
      const from = (fresh ? last : at) || { x: innerWidth / 2, y: innerHeight / 2 };
      if (fresh) document.documentElement.append(host);
      clearTimeout(leaving);
      leaving = null;
      // Show it again on each move: a dialog that opened later covers the older items of the top layer.
      if (box.matches(":popover-open")) box.hidePopover();
      box.showPopover();
      at = { x: to.x, y: to.y };
      box.style.visibility = covers ? "hidden" : "visible";
      box.style.transform = place(at);
      box.style.opacity = "1";
      for (const old of box.getAnimations()) old.cancel();
      const distance = Math.hypot(at.x - from.x, at.y - from.y);
      const ms = still() || distance < 2 ? 0 : Math.round(Math.min(${MAX_GLIDE_MS}, 150 + distance / 8));
      if (ms) box.animate({ transform: [place(from), place(at)] }, { duration: ms, easing: "cubic-bezier(0.22, 1, 0.36, 1)" });
      if (fresh && ms) box.animate({ opacity: [0, 1] }, { duration: 100 });
      return { x: at.x, y: at.y, ms };
    },
    press() {
      if (!host?.isConnected) return;
      const calm = still();
      ring.animate({ opacity: [1, 0], transform: calm ? ["none", "none"] : ["scale(0.3)", "scale(1)"] }, { duration: 450, easing: "ease-out" });
      if (!calm) arrow.animate({ transform: ["scale(1)", "scale(0.82)", "scale(1)"] }, { duration: 200, easing: "ease-out" });
    },
    hide() {
      covers += 1;
      if (!host?.isConnected) return;
      box.style.visibility = "hidden";
      // The second frame starts after the first one, which has no cursor, is drawn.
      return new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done())));
    },
    show() {
      covers = Math.max(0, covers - 1);
      if (box && !covers) box.style.visibility = "visible";
    },
    fade() {
      if (!host?.isConnected || leaving) return;
      if (still()) return remove();
      box.style.opacity = "0";
      box.animate({ opacity: [1, 0] }, { duration: 200 });
      // A timer and not the end of the animation, which a page that is not on screen never reaches.
      leaving = setTimeout(remove, 200);
    },
  };
})();`;

/** Build the script that calls one cursor function; the arguments go in as JSON, never as code. */
export function cursorCall(fn: "move" | "press" | "hide" | "show" | "fade", ...args: unknown[]): string {
  return `${CURSOR_SCRIPT}\nglobalThis.__skynetCursor[${JSON.stringify(fn)}](...${JSON.stringify(args)});`;
}

const sleep = (ms: number) => new Promise<null>((resolve) => setTimeout(() => resolve(null), ms));

/** Draws the agent's cursor in its tabs. No method throws, and each wait has a limit. */
export class AgentCursor {
  /** The tabs that got a cursor, each with its last point: a new document starts the glide there. */
  private readonly last = new WeakMap<PageTab, { x: number; y: number } | null>();

  /**
   * Args:
   *   visible: True when the user can see the tab. Other tabs get no cursor and no wait.
   */
  constructor(private readonly visible: (tab: PageTab) => boolean) {}

  /** Move the cursor to a target, and wait until it is there. */
  async glide(tab: PageTab, target: CursorTarget): Promise<void> {
    if (!this.visible(tab)) return;
    const last = this.last.get(tab) ?? null;
    this.last.set(tab, last);
    const move = this.send(tab, "move", target, last).then((reply) => {
      const to = reply as { x: number; y: number; ms: number } | null;
      if (typeof to?.ms !== "number") return 0;
      this.last.set(tab, { x: to.x, y: to.y });
      return to.ms;
    });
    const ms = await Promise.race([move, sleep(ANSWER_MS)]);
    if (ms) await sleep(Math.min(ms, MAX_GLIDE_MS));
  }

  /** Show the press mark at the cursor. */
  press(tab: PageTab): void {
    if (this.last.has(tab) && this.visible(tab)) void this.send(tab, "press");
  }

  /** Run a capture of the tab without the cursor in the picture. */
  async without<T>(tab: PageTab, capture: () => Promise<T>): Promise<T> {
    if (!this.last.has(tab)) return capture();
    await Promise.race([this.send(tab, "hide"), sleep(HIDE_MS)]);
    try {
      return await capture();
    } finally {
      void this.send(tab, "show");
    }
  }

  /** Fade the cursor out and take it off the page. */
  fade(tab: PageTab): void {
    if (this.last.has(tab)) void this.send(tab, "fade");
  }

  private async send(tab: PageTab, ...call: Parameters<typeof cursorCall>): Promise<unknown> {
    try {
      return await tab.isolated(cursorCall(...call));
    } catch {
      return null;
    }
  }
}
