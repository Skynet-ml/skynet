// A page can hold a navigation with an "unsaved changes" question. Electron never shows that
// question: it drops the navigation unless a `will-prevent-unload` handler answers before it
// returns. The engine's agent answers later, with its dialog tool, so this file keeps its blocked
// command and sends it again after a yes. The user's own reload asks in a box of the app.

/** Page-level commands whose navigation a page can block. */
const LEAVE_METHODS = new Set(["Page.navigate", "Page.navigateToHistoryEntry", "Page.reload"]);

type Send = (method: string, params?: Record<string, unknown>, sessionId?: string) => Promise<unknown>;
type Emit = (method: string, params: unknown, sessionId?: string) => void;

interface Leave {
  method: string;
  params: Record<string, unknown> | undefined;
  state: "sent" | "blocked" | "approved";
}

export class PageLeave {
  private leave: Leave | null = null;
  private asked = false;
  private readonly listeners = new Set<Emit>();

  /**
   * Args:
   *   raw: Sends a command to the page's debugger.
   *   askUser: Shows the leave question to the user and waits. True means leave.
   */
  constructor(
    private readonly raw: Send,
    private readonly askUser: () => boolean,
  ) {}

  /** The user starts a navigation, so a blocked one asks the user. */
  userLeaves(): void {
    this.asked = true;
  }

  /** Send a command of the engine. */
  async send(method: string, params?: Record<string, unknown>, sessionId?: string): Promise<unknown> {
    if (sessionId) return this.raw(method, params, sessionId);
    const blocked = this.leave?.state === "blocked" ? this.leave : null;
    if (blocked && method === "Page.handleJavaScriptDialog") {
      const accept = params?.accept === true;
      if (accept) blocked.state = "approved";
      else this.leave = null;
      this.emit("Page.javascriptDialogClosed", { result: accept, userInput: "" });
      if (accept) {
        void this.raw(blocked.method, blocked.params).catch(() => {
          if (this.leave === blocked) this.leave = null;
        });
      }
      return {};
    }
    if (LEAVE_METHODS.has(method)) {
      this.asked = false;
      this.leave = { method, params, state: "sent" };
    }
    return this.raw(method, params);
  }

  /** Listen to the page's events, without the dialog events that this file answers itself. */
  listen(listener: Emit): () => void {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  }

  /** An event came from the page's debugger. */
  message(method: string, params: unknown, sessionId?: string): void {
    if (!sessionId && method === "Page.javascriptDialogOpening") {
      if ((params as { type?: unknown } | undefined)?.type !== "beforeunload") this.leave = null;
      else if (this.leave?.state === "approved") return;
    }
    if (!sessionId && method === "Page.javascriptDialogClosed") {
      // Electron closed the question at once, but the agent did not answer it yet.
      if (this.leave?.state === "blocked") return;
      if (this.leave?.state === "approved") {
        this.leave = null;
        return;
      }
    }
    this.emit(method, params, sessionId);
  }

  /** The page blocks the navigation. Without `preventDefault` the page stays. */
  preventUnload(event: { defaultPrevented: boolean; preventDefault: () => void }): void {
    if (this.asked) {
      this.asked = false;
      if (this.askUser()) event.preventDefault();
    } else if (this.leave?.state === "approved") event.preventDefault();
    else if (this.leave?.state === "sent" && !event.defaultPrevented) this.leave.state = "blocked";
  }

  /** A navigation started: nothing waits for an answer now. */
  started(details: { isMainFrame: boolean; isSameDocument: boolean }): void {
    if (!details.isMainFrame) return;
    this.asked = false;
    if (!this.leave) return;
    if (this.leave.state === "blocked") {
      if (details.isSameDocument) return;
      this.emit("Page.javascriptDialogClosed", { result: true, userInput: "" });
    }
    this.leave = null;
  }

  /** The debugger is gone, and its commands with it. */
  reset(): void {
    this.leave = null;
  }

  private emit(method: string, params: unknown, sessionId?: string): void {
    for (const listener of [...this.listeners]) listener(method, params, sessionId);
  }
}
