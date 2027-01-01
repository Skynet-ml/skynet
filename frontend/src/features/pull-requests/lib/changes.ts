import { keepEngineWatch } from "@/features/local-engine";

/** Null means: any repository, or any pull request of it. */
interface Change {
  repository: string | null;
  number: number | null;
}
type Listener = (change: Change, from?: object) => void;

const QUIET_MS = 500;
const listeners = new Set<Listener>();
let stop: (() => void) | null = null;

/** Tells the list and the other open copies of the pull request. `from` does not hear its own change. */
export function tellPullChange(change: Change, from?: object): void {
  for (const listener of [...listeners]) listener(change, from);
}

/** Calls `run` after a change on the host. All users share one stream of the engine. */
export function onPullChange(
  run: () => void,
  self?: object,
  about: () => Change | null = () => null,
): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const listener: Listener = (change, from) => {
    if (from && from === self) return;
    const own = about();
    if (own && change.repository && change.repository !== own.repository) return;
    if (own && change.number !== null && change.number !== own.number) return;
    clearTimeout(timer);
    timer = setTimeout(run, QUIET_MS);
  };
  listeners.add(listener);
  // The stream connects again by itself. Without it, the screen still reads on open and after a change.
  stop ??= keepEngineWatch<Change>("pullReviews", "watch", [], (change) => tellPullChange(change), () => {});
  return () => {
    clearTimeout(timer);
    listeners.delete(listener);
    if (listeners.size) return;
    stop?.();
    stop = null;
  };
}
