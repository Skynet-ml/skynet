/** The flash over a captured window, and the flight of its picture to the message box. */
import { app, BrowserWindow, type Rectangle, screen } from "electron";
import { isWindows } from "./platform";

/** Nothing answers after this long, so the picture goes away. */
const WAIT_MS = 6_000;
const MIN_FLIGHT_MS = 280;
const MAX_FLIGHT_MS = 680;

const right = (r: Rectangle) => r.x + r.width;
const bottom = (r: Rectangle) => r.y + r.height;

/** The smallest rectangle that holds both. */
function around(a: Rectangle, b: Rectangle): Rectangle {
  const x = Math.min(a.x, b.x);
  const y = Math.min(a.y, b.y);
  return { x, y, width: Math.max(right(a), right(b)) - x, height: Math.max(bottom(a), bottom(b)) - y };
}

/** The displays that the flight crosses. macOS shows a window on one display only, so each gets its own. */
export function crossedDisplays(displays: readonly Rectangle[], from: Rectangle, to: Rectangle): Rectangle[] {
  const path = around(from, to);
  return displays.filter((d) => d.x < right(path) && right(d) > path.x && d.y < bottom(path) && bottom(d) > path.y);
}

/** A longer way takes longer, but never as much longer as the way itself. */
export function flightMs(from: Rectangle, to: Rectangle): number {
  const way = Math.hypot(from.x + from.width / 2 - to.x - to.width / 2, from.y + from.height / 2 - to.y - to.height / 2);
  return Math.round(MAX_FLIGHT_MS - (MAX_FLIGHT_MS - MIN_FLIGHT_MS) * Math.exp(-way / 2_000));
}

const NO_ANIMATION = "wm-window-animations-disabled";

/** Windows fades a new transparent window in for 200 ms, which hides the flash. Chromium reads the switch during the call only. */
function showOverlay(window: BrowserWindow): void {
  const change = isWindows() && !app.commandLine.hasSwitch(NO_ANIMATION);
  if (change) app.commandLine.appendSwitch(NO_ANIMATION);
  try {
    window.showInactive();
  } finally {
    // Other windows of the app keep their animations.
    if (change) app.commandLine.removeSwitch(NO_ANIMATION);
  }
}

const local = (r: Rectangle, display: Rectangle) => ({ x: r.x - display.x, y: r.y - display.y, width: r.width, height: r.height });

/** A page without any outside content: the picture, and the flash over it. */
function pageOf(from: Rectangle, how: { flash: boolean; fly: boolean }): string {
  const place = `left:${from.x}px;top:${from.y}px;width:${from.width}px;height:${from.height}px`;
  return `<!doctype html><meta charset="utf-8"><style>html,body{margin:0;overflow:hidden;background:transparent}img,div{position:fixed;${place}}img{transform-origin:0 0;object-fit:cover}div{background:#fff;opacity:0}</style>${how.fly ? `<img id="p">` : ""}<div id="f"></div><script>
const flash = () => document.getElementById("f").animate([{ opacity: 0.08 }, { opacity: 0 }], { duration: 300, easing: "cubic-bezier(.2,.8,.2,1)" }).finished.then(() => true);
const fly = (to, duration) => {
  const p = document.getElementById("p");
  const from = p.getBoundingClientRect();
  return p.animate([{ transform: "none" }, { transform: "translate(" + (to.x - from.x) + "px," + (to.y - from.y) + "px) scale(" + to.width / from.width + "," + to.height / from.height + ")" }], { duration, easing: "cubic-bezier(.2,.8,.2,1)", fill: "forwards" }).finished.then(() => true);
};
const show = (src) => new Promise((done) => {
  const p = document.getElementById("p");
  p.onload = p.onerror = () => done(true);
  p.src = src;
});
</script>`;
}

interface Flight {
  from: Rectangle;
  overlays: Array<{ window: BrowserWindow; display: Rectangle }>;
  timer: NodeJS.Timeout;
}

/** One picture at a time moves over the screens. It never takes a click or the keyboard. */
export class CaptureTransition {
  private flight: Flight | null = null;

  /**
   * Show the picture over its window, with the flash.
   *
   * Returns:
   *   True when the picture stays there and waits for `land`.
   */
  async show(from: Rectangle, picture: string, how: { flash: boolean; fly: boolean }, app: Rectangle | null): Promise<boolean> {
    this.end();
    const displays = crossedDisplays(screen.getAllDisplays().map(({ bounds }) => bounds), from, how.fly && app ? app : from);
    const flight: Flight = { from, overlays: [], timer: setTimeout(() => this.end(flight), WAIT_MS) };
    this.flight = flight;
    try {
      flight.overlays = displays.map((display) => ({ window: overlay(display), display }));
      await Promise.all(
        flight.overlays.map(async ({ window, display }) => {
          await window.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(pageOf(local(from, display), how))}`);
          // Not in the page's address: Chromium refuses one above 2 MB, and a picture can be larger.
          if (how.fly && !window.isDestroyed()) await window.webContents.executeJavaScript(`show(${JSON.stringify(picture)})`);
          if (!window.isDestroyed()) showOverlay(window);
        }),
      );
      const flashed = how.flash ? this.run(flight, () => "flash()") : Promise.resolve();
      if (how.fly) return this.flight === flight;
      await flashed;
    } catch {
      this.end(flight);
      return false;
    }
    this.end(flight);
    return false;
  }

  /** Move the picture to its place in the message box, or take it away when it has none. */
  async land(to: Rectangle | null): Promise<void> {
    const flight = this.flight;
    if (!flight) return;
    if (to) await this.run(flight, (display) => `fly(${JSON.stringify(local(to, display))}, ${flightMs(flight.from, to)})`).catch(() => {});
    this.end(flight);
  }

  /** Take the picture away. A flight that is not the one on screen changes nothing. */
  end(flight = this.flight): void {
    if (!flight) return;
    clearTimeout(flight.timer);
    for (const { window } of flight.overlays) if (!window.isDestroyed()) window.destroy();
    if (this.flight === flight) this.flight = null;
  }

  private async run(flight: Flight, code: (display: Rectangle) => string): Promise<void> {
    await Promise.all(
      flight.overlays.map(async ({ window, display }) => {
        // The window can go while its page still moves.
        if (!window.isDestroyed()) await window.webContents.executeJavaScript(code(display)).catch(() => {});
      }),
    );
  }
}

function overlay(display: Rectangle): BrowserWindow {
  const window = new BrowserWindow({
    ...display,
    alwaysOnTop: true,
    backgroundColor: "#00000000",
    enableLargerThanScreen: true,
    focusable: false,
    frame: false,
    hasShadow: false,
    resizable: false,
    show: false,
    skipTaskbar: true,
    transparent: true,
    webPreferences: { backgroundThrottling: false, contextIsolation: true, nodeIntegration: false, partition: "capture-transition", sandbox: true },
  });
  window.setAlwaysOnTop(true, "screen-saver");
  window.setIgnoreMouseEvents(true);
  return window;
}
