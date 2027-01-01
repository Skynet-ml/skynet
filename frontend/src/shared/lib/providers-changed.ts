/** Tells the composer's model list to load again after a provider change. It also tells that the engine runs again. */
export const PROVIDERS_CHANGED_EVENT = "skynet:host-cli-providers-changed";

let engineWasDown = false;

/** Tell the lists and the watches one time when an engine that did not run runs. */
export function noteEngineState(state: string): void {
  if (state !== "ready") {
    engineWasDown = true;
  } else if (engineWasDown) {
    engineWasDown = false;
    window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
  }
}
