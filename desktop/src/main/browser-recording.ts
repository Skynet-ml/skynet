// A recording of a browser tab, made for the user. The main process gives the
// web app the page's pictures; the web app makes the video file from them. The
// video never leaves the computer unless the user sends it.

export interface RecordingOptions {
  keys: boolean;
  mouse: boolean;
}

/** One thing that the web app draws into the video. */
export type RecordingEvent =
  | { type: "frame"; tabId: string; data: string; width: number; height: number }
  | { type: "key"; tabId: string; label: string }
  | { type: "press"; tabId: string; x: number; y: number }
  | { type: "ended"; tabId: string };

/** The page that a recording reads. */
export interface RecordedPage {
  readonly id: string;
  /** Start (`on`) or stop the page's pictures; returns when the page has the command. */
  frames(on: boolean, onFrame: (data: string, size: { width: number; height: number }) => void): Promise<void>;
  /** Hear the user's keys and presses; returns the unsubscribe. */
  input(onKey: (key: PressedKey) => void, onPress: (at: { x: number; y: number }) => void): () => void;
  /** Whether the cursor is in a field whose keys must stay secret. */
  secret(): Promise<boolean>;
}

export interface PressedKey {
  key: string;
  meta: boolean;
  control: boolean;
  alt: boolean;
  shift: boolean;
}

const NAMES: Record<string, string> = { Enter: "↵", Tab: "⇥", Backspace: "⌫", Delete: "⌦", Escape: "Esc", ArrowUp: "↑", ArrowDown: "↓", ArrowLeft: "←", ArrowRight: "→", " ": "Space" };

/** The text of a key press in the video, or null for a key with no name. */
export function keyLabel(input: PressedKey, mac: boolean): string | null {
  if (["Dead", "Process", "Unidentified", ""].includes(input.key)) return null;
  const parts = [
    input.control && (mac ? "⌃" : "Ctrl"),
    input.alt && (mac ? "⌥" : "Alt"),
    input.shift && (mac ? "⇧" : "Shift"),
    input.meta && (mac ? "⌘" : "Win"),
  ].filter((part): part is string => Boolean(part));
  if (!["Control", "Alt", "Shift", "Meta"].includes(input.key)) parts.push(NAMES[input.key] ?? (input.key.length === 1 ? input.key.toUpperCase() : input.key));
  return parts.join(mac ? "" : " + ") || null;
}

/** Whether the focus is in a field, a frame or a component whose keys can be secret. */
export const SECRET_FOCUS = `(() => {
  let element = document.activeElement;
  while (element?.shadowRoot?.activeElement) element = element.shadowRoot.activeElement;
  return Boolean(element && (element.localName === "iframe" || element.localName.includes("-") || element.getAttribute("type")?.toLowerCase() === "password"));
})()`;

/** At most one recording at a time: the web app has one encoder. */
export class TabRecorder {
  private current: { page: RecordedPage; stopInput: () => void } | null = null;

  constructor(
    private readonly send: (event: RecordingEvent) => void,
    /** Tells the engine, so that it keeps the page painted. */
    private readonly told: (tabId: string, on: boolean) => void,
    private readonly mac: boolean,
  ) {}

  tabId(): string | null {
    return this.current?.page.id ?? null;
  }

  async start(page: RecordedPage, options: RecordingOptions): Promise<void> {
    if (this.current) throw new Error("A recording runs already.");
    const tabId = page.id;
    const stopInput = page.input(
      (key) => {
        const label = options.keys ? keyLabel(key, this.mac) : null;
        if (!label) return;
        // A failed check counts as a secret: the key then stays out of the video.
        page.secret().then(
          (secret) => {
            if (!secret && this.current?.page === page) this.send({ type: "key", tabId, label });
          },
          () => undefined,
        );
      },
      (at) => {
        if (options.mouse) this.send({ type: "press", tabId, ...at });
      },
    );
    const mine = { page, stopInput };
    this.current = mine;
    try {
      await page.frames(true, (data, size) => {
        if (this.current?.page === page) this.send({ type: "frame", tabId, data, ...size });
      });
      // A stop during the wait ended this recording, and a newer one can run now.
      if (this.current === mine) this.told(tabId, true);
    } catch (err) {
      if (this.current === mine) this.end();
      throw err;
    }
  }

  async stop(): Promise<void> {
    const page = this.end();
    if (page) await page.frames(false, () => undefined).catch(() => undefined);
  }

  /** The tab is gone: the web app keeps what it has. */
  gone(tabId: string): void {
    if (this.current?.page.id !== tabId) return;
    this.end();
    this.send({ type: "ended", tabId });
  }

  private end(): RecordedPage | null {
    const current = this.current;
    if (!current) return null;
    this.current = null;
    current.stopInput();
    this.told(current.page.id, false);
    return current.page;
  }
}
