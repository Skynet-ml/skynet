import type { AppLink } from "./deep-link";
import type { FinishResult, StartResult } from "./hosted-link";
import type { RemoteControlAnswer } from "./remote-consent";

/*
 * Phone control needs an approval in the browser (SKY-1710). The server gives it only to a sign-in that asks for it,
 * so the app signs in again while it runs. The browser opens only when the person turns phone control on or presses
 * the button: a cancelled or failed approval changes nothing, and the settings then show the button.
 */

export interface ApprovalDeps {
  /** Null while the local backend does not run. */
  link: () => { start(provider: undefined, remote: true): Promise<StartResult>; finish(code: string, state: string): Promise<FinishResult> } | null;
  /** Read the state of phone control. Null while the backend does not run. */
  read: () => Promise<RemoteControlAnswer | null>;
  openBrowser: (url: string) => Promise<void>;
  /** Runs after the browser gave an approval. */
  onApproved: () => void;
  log: (line: string) => void;
}

/** Get the approval of phone control for the account link of this computer. */
export class PhoneApproval {
  /** The browser page that may answer. A new page replaces an older one. */
  private waiting: string | null = null;
  private asking = false;

  constructor(private readonly deps: ApprovalDeps) {}

  /** Open the approval page when phone control is on without an approval. False when the page did not open. */
  async ask(): Promise<boolean> {
    if (this.asking) return true;
    this.asking = true;
    try {
      const state = await this.deps.read();
      if (state?.enabled !== true || state.connection !== "unapproved") return true;
      const started = await this.deps.link()?.start(undefined, true);
      if (!started?.ok) {
        this.deps.log(`phone control: no approval page (${started ? started.detail : "the backend does not run"})`);
        return false;
      }
      this.waiting = new URL(started.url).searchParams.get("state");
      await this.deps.openBrowser(started.url);
      return true;
    } catch (err) {
      this.waiting = null;
      this.deps.log(`phone control: the approval page did not open: ${err instanceof Error ? err.message : String(err)}`);
      return false;
    } finally {
      this.asking = false;
    }
  }

  /** Take the answer of the browser. False for a link that is not the answer of the open approval page. */
  async take(link: AppLink): Promise<boolean> {
    if (link.kind !== "code" && link.kind !== "denied" && link.kind !== "error") return false;
    if (!this.waiting || link.state !== this.waiting) return false;
    this.waiting = null;
    if (link.kind !== "code") {
      this.deps.log(`phone control: not approved in the browser (${link.kind === "error" ? link.error : "declined"})`);
      return true;
    }
    try {
      // The person can turn phone control off, or sign out, while the page is open.
      if ((await this.deps.read())?.enabled !== true) {
        this.deps.log("phone control: ignored an approval, because phone control is off");
        return true;
      }
      const result = await this.deps.link()?.finish(link.code, link.state);
      if (result?.ok) this.deps.onApproved();
      else this.deps.log(`phone control: the approval failed: ${result ? result.detail : "the backend does not run"}`);
    } catch (err) {
      this.deps.log(`phone control: the approval failed: ${err instanceof Error ? err.message : String(err)}`);
    }
    return true;
  }
}
