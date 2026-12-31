/** A download runs in T3 for as long as its request is open, which is longer than a call from the page may take. */
import type { SpeechDownload } from "./types.ts";

/** T3's own client gives a download, a link and a first load this long. */
export const LONG_MS = 30 * 60_000;

interface T3Download {
  readonly state: SpeechDownload["state"];
  readonly size: number;
  readonly downloaded?: number | undefined;
  readonly linkedFrom?: string | undefined;
}

export class SpeechDownloads {
  readonly #open = new Map<string, symbol>();
  readonly #failed = new Set<string>();

  start(model: string, download: () => Promise<unknown>): void {
    if (this.#open.has(model)) return;
    const run = Symbol(model);
    this.#open.set(model, run);
    this.#failed.delete(model);
    // A download that the user stopped, or that a newer one replaced, says nothing about the state of now.
    const end = (failed: boolean) => {
      if (this.#open.get(model) !== run) return;
      this.#open.delete(model);
      if (failed) this.#failed.add(model);
    };
    download().then(() => end(false), () => end(true));
  }

  stopped(model: string): void {
    this.#open.delete(model);
    this.#failed.delete(model);
  }

  toDownload(model: string, { state, size, downloaded, linkedFrom }: T3Download): SpeechDownload {
    return {
      state: state === "downloadable" && this.#open.has(model) ? "downloading" : state,
      size,
      downloaded: downloaded ?? null,
      linkedFrom: linkedFrom ?? null,
      failed: this.#failed.has(model) && state === "downloadable",
    };
  }
}
