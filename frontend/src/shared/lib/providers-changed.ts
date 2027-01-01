/** Tells the composer's model list to load again after a provider change. It also tells that the engine runs again. */
export const PROVIDERS_CHANGED_EVENT = "skynet:host-cli-providers-changed";

let engineWasDown = false;

/** A part of the page saw no engine, so it needs the event when the engine runs again. */
export function noteEngineDown(): void {
  engineWasDown = true;
}

export const engineNewsWaits = () => engineWasDown;

/** Tell the lists and the watches one time that the engine runs again. Only the poll calls this: its wait keeps the lists, which read the state again, from a fast loop. */
export function tellEngineRuns(): void {
  if (!engineWasDown) return;
  engineWasDown = false;
  window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
}
