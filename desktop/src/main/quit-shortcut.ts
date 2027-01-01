/**
 * The quit keys (⌘Q, or Ctrl+Q) as T3 Code handles them: hold, press twice, or quit at once.
 *
 * T3 Code also asks macOS whether the key is still down, through a native module.
 * This app has none, so only repeated keydowns prove a hold. A Mac without key repeat
 * quits with two presses, which therefore work in hold mode too, as the hint says.
 */

export const QUIT_HOLD_DURATION_MS = 1200;
export const QUIT_DOUBLE_PRESS_MS = 500;
// macOS drops a letter's keyUp while Command is down, so a release-based timer would quit
// anyway. Once held, the quit waits for the Q keyUp or for a quiet time: later repeats must
// not reach the next app.
const RELEASE_GRACE_MS = 600;
// A slow repeat rate can be longer than the fixed time.
const REPEAT_CADENCE_MULTIPLIER = 2;

export type QuitMode = "hold" | "double-click" | "direct";
export type QuitHint = { state: "down"; mode: Exclude<QuitMode, "direct"> } | { state: "up" };

export interface KeyInput {
  type: string;
  key: string;
  code: string;
  meta: boolean;
  control: boolean;
  alt: boolean;
  shift: boolean;
  isAutoRepeat: boolean;
}

export interface QuitShortcutOptions {
  platform: NodeJS.Platform;
  mode: () => QuitMode;
  /** Show or hide the hint in the page. */
  notify: (hint: QuitHint) => void;
  /** Take the window out of sight while the keys are still down. It must keep the keyboard. */
  conceal: () => void;
  quit: () => void;
}

/** A letter that types "q", or the Q key of a layout without Latin letters. Punctuation on that key does not count. */
function isQ({ key, code }: KeyInput): boolean {
  if (!/^\p{L}$/u.test(key)) return false;
  return key.toLowerCase() === "q" || (code === "KeyQ" && !/^\p{Script=Latin}$/u.test(key));
}

/** Build the `before-input-event` handler of the app window. */
export function quitShortcut(options: QuitShortcutOptions): (event: { preventDefault: () => void }, input: KeyInput) => void {
  const mac = options.platform === "darwin";
  const modifier = mac ? "meta" : "control";
  let timer: NodeJS.Timeout | undefined;
  /** The mode of the press whose hint shows now. */
  let pressed: Exclude<QuitMode, "direct"> | null = null;
  let quitOnRelease = false;
  let heldSince = 0;
  let lastPressAt: number | undefined;
  let lastRepeatAt = 0;
  let cadenceMs = 0;

  const release = (keepSecondPress = false): void => {
    quitOnRelease = false;
    if (!pressed || (keepSecondPress && pressed === "double-click")) return;
    clearTimeout(timer);
    pressed = null;
    options.notify({ state: "up" });
  };
  const quitNow = (): void => {
    release();
    lastPressAt = undefined;
    options.quit();
  };
  const quitWhenQuiet = (): void => {
    clearTimeout(timer);
    timer = setTimeout(quitNow, Math.max(RELEASE_GRACE_MS, cadenceMs * REPEAT_CADENCE_MULTIPLIER));
  };

  return (event, input) => {
    const q = isQ(input);
    const isModifier = input.key.toLowerCase() === modifier;
    if (input.type === "keyUp") {
      if (q && quitOnRelease) quitNow();
      else if (isModifier && quitOnRelease) quitWhenQuiet();
      else if (q || isModifier) release(true);
      return;
    }
    if (input.type !== "keyDown") return;

    const now = performance.now();
    const extra = (mac ? input.control : input.meta) || input.alt || input.shift;
    const chord = (mac ? input.meta : input.control) && !extra && q;
    if (chord && input.isAutoRepeat) {
      cadenceMs = now - (lastRepeatAt || heldSince);
      lastRepeatAt = now;
    }
    if (quitOnRelease) {
      event.preventDefault();
      if (q) quitWhenQuiet();
      return;
    }
    if (!chord) {
      // Another key ends the press: macOS may not send the keyUp of Q.
      if (!input.isAutoRepeat && (!isModifier || extra)) {
        lastPressAt = undefined;
        release();
      }
      return;
    }

    event.preventDefault();
    if (input.isAutoRepeat) {
      if (pressed === "hold" && now - heldSince >= QUIT_HOLD_DURATION_MS) {
        quitOnRelease = true;
        options.conceal();
        quitWhenQuiet();
      }
      return;
    }

    const second = lastPressAt !== undefined && now - lastPressAt <= QUIT_DOUBLE_PRESS_MS;
    lastPressAt = now;
    release();
    const mode = options.mode();
    if (mode === "direct" || second) return quitNow();
    pressed = mode;
    heldSince = now;
    lastRepeatAt = 0;
    cadenceMs = 0;
    options.notify({ state: "down", mode });
    timer = setTimeout(release, mode === "hold" ? QUIT_HOLD_DURATION_MS + RELEASE_GRACE_MS : QUIT_DOUBLE_PRESS_MS);
  };
}
