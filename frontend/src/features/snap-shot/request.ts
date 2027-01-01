/** The app search asks the composer on screen for a screen capture. */

/** A composer that opens later than this is not the one that the user asked for. */
const WAITS_MS = 10_000;

const open: Array<() => void> = [];
let asked = 0;

/** Open the window choice. False when no composer is on screen: the next one opens it. */
export function requestSnapShot(): boolean {
  const show = open.at(-1);
  if (show) show();
  else asked = Date.now();
  return show !== undefined;
}

/** Answer the requests until the returned call. */
export function answerSnapRequests(show: () => void): () => void {
  open.push(show);
  if (Date.now() - asked < WAITS_MS) show();
  asked = 0;
  return () => void open.splice(open.indexOf(show), 1);
}
