import en from "./locales/en.json";
import { failedStep, runningFill, runningTime, STARTUP_STEPS, stepPhase, stepTime as formatStepTime, type Timeline } from "../shared/timeline";
import { startGame, type Game } from "../../../frontend/src/shared/ui/evolution-runner/game";
import { showFace } from "../../../frontend/src/shared/ui/evolution-runner/face";
import { showPixels, spinRestart, type Look } from "../../../frontend/src/shared/ui/evolution-runner/pixel-font";
import { mountWordmark, mountWordmarkPhrase } from "./wordmark";

type Kind =
  | "checking"
  | "macos_too_old"
  | "runtime_stopped"
  | "image_missing"
  | "copy_docker_stopped"
  | "copy_docker_missing"
  | "copy_ask"
  | "copy_failed"
  | "starting"
  | "sign_in"
  | "ready"
  | "error";

interface State {
  kind: Kind;
  runtime: { macos: string; macosOk: boolean; path: string | null; running: boolean; error: string | null } | null;
  step?: string;
  timeline?: Timeline;
  error?: string;
  backupDir?: string;
  signIn?: "waiting" | "signed_out" | "unavailable" | "unreachable" | "failed" | "declined";
}

type EmailResult = { ok: true } | { ok: false; code: string };

interface Bridge {
  getState(): Promise<State>;
  recheck(): Promise<void>;
  chooseCopy(choice: "keep" | "replace" | "empty"): Promise<void>;
  fit(height: number): Promise<void>;
  openLogs(): Promise<void>;
  copyLogs(): Promise<void>;
  signIn(provider?: "google" | "github"): Promise<void>;
  emailStart(email: string): Promise<EmailResult>;
  emailVerify(input: { email: string; code: string; totpCode?: string; recoveryCode?: string }): Promise<EmailResult>;
  onState(listener: (state: State) => void): () => void;
}

declare global {
  interface Window {
    skynetDesktop: Bridge;
  }
}

// The whole startup window is English in every system language, like the Claude
// app. The web app inside the window still follows the user's language.
const PRIVACY_URL = "https://skynetml.com/privacy";

/** The words for the computer that runs the app. Chromium reports "Win32" on every Windows, also on Arm. */
function systemWords(platform: string): Record<string, string> {
  return platform === "Win32" ? { system: "Windows", computer: "PC" } : { system: "Mac", computer: "Mac" };
}

/** On Windows the API loads the sandbox image when a run starts, so startup has no such step. */
function startupSteps(platform: string): string[] {
  return STARTUP_STEPS.filter((name) => platform !== "Win32" || name !== "sandbox");
}

const SYSTEM_WORDS = systemWords(navigator.platform);

function t(key: string, vars: Record<string, string> = {}): string {
  const text = en[key as keyof typeof en] ?? key;
  return text.replace(/\{(\w+)\}/g, (_, name: string) => vars[name] ?? SYSTEM_WORDS[name] ?? "");
}

const seconds = (n: string) => t("timeline.seconds", { n });

function stepTime(ms: number): string {
  return formatStepTime(ms, seconds);
}

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  props: { className?: string; text?: string; dir?: string } = {},
  children: Node[] = [],
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (props.className) node.className = props.className;
  if (props.text !== undefined) node.textContent = props.text;
  if (props.dir) node.dir = props.dir;
  for (const child of children) node.append(child);
  return node;
}

function button(label: string, variant: "primary" | "secondary", onClick: () => void): HTMLButtonElement {
  const b = el("button", { className: `btn btn-${variant}`, text: label });
  b.type = "button";
  b.addEventListener("click", onClick);
  return b;
}

// Phosphor bold, the icon set and weight of the web app (frontend/src/shared/ui/icons.tsx).
const ICONS = {
  copy: ["M216,28H88A12,12,0,0,0,76,40V76H40A12,12,0,0,0,28,88V216a12,12,0,0,0,12,12H168a12,12,0,0,0,12-12V180h36a12,12,0,0,0,12-12V40A12,12,0,0,0,216,28ZM156,204H52V100H156Zm48-48H180V88a12,12,0,0,0-12-12H100V52H204Z"],
  recheck: ["M244,56v48a12,12,0,0,1-12,12H184a12,12,0,1,1,0-24H201.1l-19-17.38c-.13-.12-.26-.24-.38-.37A76,76,0,1,0,127,204h1a75.53,75.53,0,0,0,52.15-20.72,12,12,0,0,1,16.49,17.45A99.45,99.45,0,0,1,128,228h-1.37A100,100,0,1,1,198.51,57.06L220,76.72V56a12,12,0,0,1,24,0Z"],
  folder: ["M248.23,112.31A20,20,0,0,0,232,104H220V88a20,20,0,0,0-20-20H132L105.34,48a20.12,20.12,0,0,0-12-4H40A20,20,0,0,0,20,64V208a12,12,0,0,0,12,12H211.1a12,12,0,0,0,11.33-8l28.49-81.47.06-.17A20,20,0,0,0,248.23,112.31ZM92,68l28.8,21.6A12,12,0,0,0,128,92h68v12H69.77a20,20,0,0,0-18.94,13.58L44,137.15V68ZM202.59,196H48.89l23.72-68H226.37Z"],
};

// The Feather check. The web app moved to a one-stroke check; the startup screen keeps this one. Stroked, unlike the Phosphor icons.
const CHECK_PATHS = ["M3 11.4Q6.6 12.4 9.1 18.3C12.2 12.8 16.2 7.7 21 5.3", "M14.8 17.8Q17 14.1 20.4 12"];

function checkIcon(): SVGSVGElement {
  const svg = icon(CHECK_PATHS);
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.classList.add("feather-check");
  for (const path of svg.querySelectorAll("path")) path.setAttribute("pathLength", "1");
  return svg;
}

function icon(paths: string[]): SVGSVGElement {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 256 256");
  svg.setAttribute("aria-hidden", "true");
  for (const d of paths) {
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

/** A square icon button; its label shows as a tooltip and names it for screen readers. */
function iconButton(label: string, paths: string[], onClick: (b: HTMLButtonElement) => void): HTMLButtonElement {
  const b = el("button", { className: "icon-btn" }, [icon(paths)]);
  b.type = "button";
  b.dataset.tip = label;
  b.setAttribute("aria-label", label);
  b.addEventListener("click", () => onClick(b));
  return b;
}

/**
 * The error text with icon buttons on its side: check again where the screen
 * has no other retry, copy the error and the log tails as one report to paste
 * into a coding agent, and open the logs folder.
 */
function errorBox(error: string, bridge: Bridge, recheck = false): HTMLElement {
  const copy = iconButton(t("action.copy_logs"), ICONS.copy, (b) => {
    void bridge.copyLogs().then(() => {
      b.replaceChildren(checkIcon());
      b.dataset.tip = t("action.copied");
      setTimeout(() => {
        b.replaceChildren(icon(ICONS.copy));
        b.dataset.tip = t("action.copy_logs");
      }, 1500);
    });
  });
  const open = iconButton(t("action.logs"), ICONS.folder, () => void bridge.openLogs());
  const again = iconButton(t("action.recheck"), ICONS.recheck, () => recheckStartup(bridge));
  // The error text is English, so the box keeps the left-to-right layout in Hebrew too.
  return el("div", { className: "error-box", dir: "ltr" }, [
    el("pre", { className: "error-text", text: error }),
    el("div", { className: "error-tools" }, recheck ? [again, copy, open] : [copy, open]),
  ]);
}

// A retry can fail again within milliseconds. The retry look stays this long, so the screen does not flash.
const RETRY_MIN_MS = 1100;
let retrying = false;
let retried = false;
/** Ends the retry look, once it showed long enough and the main process answered. */
let endRetry: (() => void) | null = null;

function recheckStartup(bridge: Bridge): void {
  if (retrying) return;
  const row = document.querySelector<HTMLElement>(".tl-fail");
  if (row) {
    retrying = true;
    row.closest(".timeline")?.classList.add("tl-retrying");
    row.querySelector(".tl-icon")?.replaceChildren(el("span", { className: "spinner" }));
    const before = lastState;
    let held = false;
    endRetry = () => {
      if (!held || lastState === before) return;
      endRetry = null;
      retrying = false;
      retried = true;
      if (lastState) show(lastState);
      retried = false;
    };
    setTimeout(() => {
      held = true;
      endRetry?.();
    }, RETRY_MIN_MS);
  }
  void bridge.recheck();
}

type RowStatus = "ok" | "fail" | "active" | "pending";

const STEP_ICONS: Record<Exclude<RowStatus, "ok">, string[]> = {
  active: ["M236,128a108,108,0,0,1-216,0c0-42.52,24.73-81.34,63-98.9A12,12,0,1,1,93,50.91C63.24,64.57,44,94.83,44,128a84,84,0,0,0,168,0c0-33.17-19.24-63.43-49-77.09A12,12,0,1,1,173,29.1C211.27,46.66,236,85.48,236,128Z"],
  pending: ["M128,20A108,108,0,1,0,236,128,108.12,108.12,0,0,0,128,20Zm0,192a84,84,0,1,1,84-84A84.09,84.09,0,0,1,128,212Z"],
  fail: ["M240.26,186.1,152.81,34.23h0a28.74,28.74,0,0,0-49.62,0L15.74,186.1a27.45,27.45,0,0,0,0,27.71A28.31,28.31,0,0,0,40.55,228h174.9a28.31,28.31,0,0,0,24.79-14.19A27.45,27.45,0,0,0,240.26,186.1Zm-20.8,15.7a4.46,4.46,0,0,1-4,2.2H40.55a4.46,4.46,0,0,1-4-2.2,3.56,3.56,0,0,1,0-3.73L124,46.2a4.77,4.77,0,0,1,8,0l87.44,151.87A3.56,3.56,0,0,1,219.46,201.8ZM116,136V104a12,12,0,0,1,24,0v32a12,12,0,0,1-24,0Zm28,40a16,16,0,1,1-16-16A16,16,0,0,1,144,176Z"],
};

// What each step works on; the mark turns into the check when the step is done.
const STEP_GLYPHS: Record<string, string[]> = {
  secrets: ["M196,76a16,16,0,1,1-16-16A16,16,0,0,1,196,76Zm48,22.74A84.3,84.3,0,0,1,160.11,180H160a83.52,83.52,0,0,1-23.65-3.38l-7.86,7.87A12,12,0,0,1,120,188H108v12a12,12,0,0,1-12,12H84v12a12,12,0,0,1-12,12H40a20,20,0,0,1-20-20V187.31a19.86,19.86,0,0,1,5.86-14.14l53.52-53.52A84,84,0,1,1,244,98.74ZM202.43,53.57A59.48,59.48,0,0,0,158,36c-32,1-58,27.89-58,59.89a59.69,59.69,0,0,0,4.2,22.19,12,12,0,0,1-2.55,13.21L44,189v23H60V200a12,12,0,0,1,12-12H84V176a12,12,0,0,1,12-12h19l9.65-9.65a12,12,0,0,1,13.22-2.55A59.58,59.58,0,0,0,160,156h.08c32,0,58.87-26.07,59.89-58A59.55,59.55,0,0,0,202.43,53.57Z"],
  runtime: ["M156,88H100a12,12,0,0,0-12,12v56a12,12,0,0,0,12,12h56a12,12,0,0,0,12-12V100A12,12,0,0,0,156,88Zm-12,56H112V112h32Zm88-4H220V116h12a12,12,0,0,0,0-24H220V56a20,20,0,0,0-20-20H164V24a12,12,0,0,0-24,0V36H116V24a12,12,0,0,0-24,0V36H56A20,20,0,0,0,36,56V92H24a12,12,0,0,0,0,24H36v24H24a12,12,0,0,0,0,24H36v36a20,20,0,0,0,20,20H92v12a12,12,0,0,0,24,0V220h24v12a12,12,0,0,0,24,0V220h36a20,20,0,0,0,20-20V164h12a12,12,0,0,0,0-24Zm-36,56H60V60H196Z"],
  postgres: ["M196,35.52C177.62,25.51,153.48,20,128,20S78.38,25.51,60,35.52C39.37,46.79,28,62.58,28,80v96c0,17.42,11.37,33.21,32,44.48,18.35,10,42.49,15.52,68,15.52s49.62-5.51,68-15.52c20.66-11.27,32-27.06,32-44.48V80C228,62.58,216.63,46.79,196,35.52ZM204,128c0,17-31.21,36-76,36s-76-19-76-36v-8.46a88.9,88.9,0,0,0,8,4.94c18.35,10,42.49,15.52,68,15.52s49.62-5.51,68-15.52a88.9,88.9,0,0,0,8-4.94ZM128,44c44.79,0,76,19,76,36s-31.21,36-76,36S52,97,52,80,83.21,44,128,44Zm0,168c-44.79,0-76-19-76-36v-8.46a88.9,88.9,0,0,0,8,4.94c18.35,10,42.49,15.52,68,15.52s49.62-5.51,68-15.52a88.9,88.9,0,0,0,8-4.94V176C204,193,172.79,212,128,212Z"],
  sandbox: ["M225.6,62.64l-88-48.17a19.91,19.91,0,0,0-19.2,0l-88,48.17A20,20,0,0,0,20,80.19v95.62a20,20,0,0,0,10.4,17.55l88,48.17a19.89,19.89,0,0,0,19.2,0l88-48.17A20,20,0,0,0,236,175.81V80.19A20,20,0,0,0,225.6,62.64ZM128,36.57,200,76,128,115.4,56,76ZM44,96.79l72,39.4v76.67L44,173.44Zm96,116.07V136.19l72-39.4v76.65Z"],
  python: ["M71.68,97.22,34.74,128l36.94,30.78a12,12,0,1,1-15.36,18.44l-48-40a12,12,0,0,1,0-18.44l48-40A12,12,0,0,1,71.68,97.22Zm176,21.56-48-40a12,12,0,1,0-15.36,18.44L221.26,128l-36.94,30.78a12,12,0,1,0,15.36,18.44l48-40a12,12,0,0,0,0-18.44ZM164.1,28.72a12,12,0,0,0-15.38,7.18l-64,176a12,12,0,0,0,7.18,15.37A11.79,11.79,0,0,0,96,228a12,12,0,0,0,11.28-7.9l64-176A12,12,0,0,0,164.1,28.72Z"],
  migrations: ["M234.36,170A12,12,0,0,1,230,186.37l-96,56a12,12,0,0,1-12.1,0l-96-56a12,12,0,0,1,12.09-20.74l90,52.48L218,165.63A12,12,0,0,1,234.36,170ZM218,117.63,128,170.11,38.05,117.63A12,12,0,0,0,26,138.37l96,56a12,12,0,0,0,12.1,0l96-56A12,12,0,0,0,218,117.63ZM20,80a12,12,0,0,1,6-10.37l96-56a12.06,12.06,0,0,1,12.1,0l96,56a12,12,0,0,1,0,20.74l-96,56a12,12,0,0,1-12.1,0l-96-56A12,12,0,0,1,20,80Zm35.82,0L128,122.11,200.18,80,128,37.89Z"],
  api: ["M208,36H48A20,20,0,0,0,28,56V200a20,20,0,0,0,20,20H208a20,20,0,0,0,20-20V56A20,20,0,0,0,208,36Zm-4,24v56H52V60ZM52,196V140H204v56ZM160,88a16,16,0,1,1,16,16A16,16,0,0,1,160,88Zm32,80a16,16,0,1,1-16-16A16,16,0,0,1,192,168Z"],
  frontend: ["M216,36H40A20,20,0,0,0,20,56V200a20,20,0,0,0,20,20H216a20,20,0,0,0,20-20V56A20,20,0,0,0,216,36Zm-4,24V84H44V60ZM44,196V108H212v88Z"],
};

const MORPH_MS = 560;
// When each step's check started to replace its glyph; a rebuild continues the morph.
const morphStart = new Map<string, number>();

function stepIcon(name: string, phase: RowStatus | "done", index: number): HTMLElement {
  const layer = (paths: string[], className: string) => {
    const svg = icon(paths);
    svg.classList.add(className);
    return svg;
  };
  const mark = el("span", { className: "tl-icon" });
  if (phase === "fail") {
    mark.append(layer(STEP_ICONS.fail, "tl-glyph"));
    return mark;
  }
  const glyph = layer(STEP_GLYPHS[name] ?? STEP_ICONS.pending, "tl-glyph");
  if (phase !== "done") {
    morphStart.delete(name);
    mark.append(glyph);
    return mark;
  }
  const check = checkIcon();
  check.classList.add("tl-check");
  mark.append(glyph, check);
  // Under the boot intro the rows are hidden, so the morph waits for them to arrive.
  if (bootPhase !== "intro" && !morphStart.has(name)) {
    const arrived = revealAt + 560 + index * 50;
    morphStart.set(name, Math.max(Date.now(), arrived));
  }
  const start = morphStart.get(name);
  if (start === undefined || Date.now() - start < MORPH_MS) {
    mark.classList.add("tl-morph");
    mark.style.setProperty("--morph-delay", `${(start ?? Date.now()) - Date.now()}ms`);
  } else {
    glyph.remove();
  }
  return mark;
}

// The running step's clock and bar update from here; render() replaces it.
let tick: (() => void) | null = null;
setInterval(() => tick?.(), 250);
// The running step's bar moves every frame.
let frame: (() => void) | null = null;
const onFrame = () => {
  frame?.();
  requestAnimationFrame(onFrame);
};
requestAnimationFrame(onFrame);
// How far each step's bar got while it ran; its fill to the end starts from here.
const shownFill = new Map<string, number>();

// Startup opens on a centered "Starting Skynet" with a spinner. After
// BOOT_HOLD_MS it gives way to the step table, once per window.
const BOOT_HOLD_MS = 1400;
let bootPhase: "pending" | "intro" | "done" = "pending";
let revealAt = 0;

// One title for the window's life: a rebuild moves it, so its morph runs on.
let bootTitle: HTMLElement | null = null;

function bootIntro(): HTMLElement {
  if (!bootTitle) {
    bootTitle = el("h1", { className: "tl-boot-title" });
    bootTitle.setAttribute("aria-label", t("starting.title"));
    const mark = el("span", { className: "welcome-wordmark" });
    bootTitle.append(mark);
    mountWordmarkPhrase(mark, t("starting.title").toUpperCase());
  }
  const intro = el("div", { className: "tl-boot" }, [bootTitle, el("span", { className: "spinner tl-boot-spinner" })]);
  intro.setAttribute("role", "status");
  return intro;
}

/** A startup that stopped: the step it stopped on, and what the screen says about it. */
interface Failure {
  step: string | null;
  detail: HTMLElement;
}

const FAILURES: Kind[] = ["macos_too_old", "runtime_stopped", "image_missing", "error", "copy_failed"];

function timelinePanel(timeline: Timeline, failure: Failure | null): HTMLElement {
  const updates: ((now: number) => void)[] = [];
  frame = null;

  // Every step has a bar, like a stack of tqdm lines: full when done, empty
  // while it waits, and filling with the clock while it runs.
  const rows = timeline.steps.map((step, index) => {
    const phase = step.name === failure?.step ? "fail" : stepPhase(step);
    const time = el("span", { className: "tl-time", dir: "ltr" });
    const fill = el("div", { className: "tl-fill" });
    const row = el("li", { className: `tl-step tl-${phase}` }, [
      stepIcon(step.name, phase, index),
      el("span", { className: "tl-label", text: t(`step.${step.name}`) }),
      el("div", { className: "tl-bar" }, [fill]),
      time,
    ]);
    row.style.setProperty("--i", String(index));
    const estimate = step.estimateMs;
    if (phase === "done") {
      time.textContent = stepTime(step.durationMs as number);
      fill.style.setProperty("--p", "1");
      // Runs with the check's morph, and like it continues through a rebuild.
      const start = morphStart.get(step.name);
      if (start === undefined || Date.now() - start < MORPH_MS) {
        fill.classList.add("tl-filling");
        fill.style.setProperty("--from", String(shownFill.get(step.name) ?? 0));
        fill.style.setProperty("--fill-delay", `${(start ?? Date.now()) - Date.now()}ms`);
      }
    }
    if (phase === "pending" && estimate !== undefined) time.textContent = `~${stepTime(estimate)}`;
    if (phase === "fail") row.setAttribute("aria-current", "step");
    // A stopped startup has no running clock.
    if (phase !== "active" || failure) return row;

    row.setAttribute("aria-current", "step");
    const startedAt = step.startedAt as number;
    frame = () => {
      const p = runningFill(Date.now() - startedAt, estimate);
      shownFill.set(step.name, p);
      fill.style.setProperty("--p", String(p));
    };
    frame();
    updates.push((now) => {
      time.textContent = runningTime(now - startedAt, estimate, seconds);
    });
    return row;
  });

  tick = () => {
    const now = Date.now();
    for (const update of updates) update(now);
  };
  tick();

  const card = el("div", { className: "timeline" });
  const list = el("ol", { className: "tl-steps" }, rows);
  card.append(list);
  if (failure) {
    if (retried) {
      card.classList.add("tl-refailed");
      // The class clips the error while its row opens; afterwards the buttons' tooltips must show.
      setTimeout(() => card.classList.remove("tl-refailed"), 500);
    }
    const detail = el("li", { className: "tl-error" }, [failure.detail]);
    const failed = timeline.steps.findIndex((step) => step.name === failure.step);
    if (failed < 0) list.append(detail);
    else rows[failed].after(detail);
    return card;
  }
  // The clock changes every second; screen readers must not hear every tick.
  card.setAttribute("aria-live", "off");
  if (bootPhase === "intro") {
    card.classList.add("tl-booting");
    card.append(bootIntro());
  } else {
    // The arrival ends when the last row's bar is drawn (onboarding.css delays);
    // a rebuild before then continues it.
    const revealMs = 260 + Math.max(0, rows.length - 1) * 50 + 480;
    const since = Date.now() - revealAt;
    if (since < revealMs) {
      // A rebuild mid-arrival picks the animation up where it is.
      card.classList.add("tl-reveal");
      card.style.setProperty("--reveal-offset", `-${since}ms`);
      const leaving = bootIntro();
      leaving.removeAttribute("role");
      leaving.setAttribute("aria-hidden", "true");
      card.append(leaving);
    }
  }
  return card;
}

function panelBody(state: State): Node[] {
  const bridge = window.skynetDesktop;
  const nodes: Node[] = [];
  const actions = (...buttons: HTMLButtonElement[]) => el("div", { className: "actions" }, buttons);

  switch (state.kind) {
    case "checking":
      break;
    case "macos_too_old":
      nodes.push(errorBox(state.runtime?.macos ? `macOS ${state.runtime.macos}` : "macOS", bridge, true));
      break;
    case "runtime_stopped":
      nodes.push(errorBox(state.runtime?.error || t("runtime_stopped.missing"), bridge, true));
      break;
    case "image_missing":
      nodes.push(errorBox(state.error ?? "", bridge, true));
      break;
    case "copy_docker_stopped":
    case "copy_docker_missing":
      nodes.push(actions(button(t("action.retry"), "primary", () => void bridge.recheck())));
      break;
    case "copy_ask":
      if (state.backupDir) nodes.push(el("pre", { className: "detail", text: state.backupDir, dir: "ltr" }));
      nodes.push(
        actions(
          button(t("copy_ask.keep"), "primary", () => void bridge.chooseCopy("keep")),
          button(t("copy_ask.replace"), "secondary", () => void bridge.chooseCopy("replace")),
        ),
      );
      break;
    case "copy_failed":
      nodes.push(errorBox(state.error ?? "", bridge));
      nodes.push(
        actions(
          button(t("action.retry"), "primary", () => void bridge.recheck()),
          button(t("copy_failed.start_empty"), "secondary", () => void bridge.chooseCopy("empty")),
        ),
      );
      break;
    case "starting":
    // Every sign-in step except the first hosted check has its own screen (signInCard).
    case "sign_in":
    case "ready":
      break;
    case "error":
      nodes.push(errorBox(state.error ?? "", bridge, true));
      break;
  }
  return nodes;
}

// The email sign-in runs in the card: the email, then the emailed code, then
// the second factor when the account has one. The step lives here, so a new
// state from the main process does not reset what the user typed.
type EmailStep =
  | { kind: "email" }
  | { kind: "code"; email: string }
  | { kind: "second"; email: string; code: string; recovery: boolean };
let emailStep: EmailStep = { kind: "email" };
let emailDraft = "";
let emailBusy = false;
let emailError: { key: string; browser: boolean } | null = null;
let emailNote = "";
// An email step that failed because hosted did not answer shows the
// no-connection page until "Try again", like an unreachable link check.
let emailOffline = false;

// Error codes from the hosted email sign-in; any other code shows the general text.
const EMAIL_ERRORS: Record<string, string> = {
  "accounts.invalid_email": "signin.error.invalid_email",
  "desktop.email_unavailable": "signin.error.email_unavailable",
  "desktop.invalid_code": "signin.error.invalid_code",
  "accounts.invalid_second_factor": "signin.error.invalid_second_factor",
  "rate_limit.exceeded": "signin.error.rate_limited",
  "accounts.signups_closed": "signin.error.signups_closed",
  "accounts.monthly_capacity_reached": "signin.error.capacity",
};
// These refusals can still finish in the browser.
const BROWSER_FALLBACK = new Set(["desktop.email_unavailable", "hosted_link.not_configured"]);

const GOOGLE_MARK =
  '<svg aria-hidden="true" width="18" height="18" viewBox="0 0 48 48"><path fill="#FFC107" d="M43.6 20.1H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 13 4 4 13 4 24s9 20 20 20 20-9 20-20c0-1.3-.1-2.6-.4-3.9z"/><path fill="#FF3D00" d="m6.3 14.7 6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"/><path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2c-2 1.5-4.5 2.4-7.2 2.4-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z"/><path fill="#1976D2" d="M43.6 20.1H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.6-.4-3.9z"/></svg>';

// GitHub's mark; currentColor keeps it readable on the light and the dark card.
const GITHUB_MARK =
  '<svg aria-hidden="true" width="18" height="18" viewBox="0 0 16 16" fill="currentColor"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0 0 16 8c0-4.42-3.58-8-8-8z"/></svg>';

function rebuildSignInCard(): void {
  if (lastState) (document.getElementById("signin-card") as HTMLElement).replaceChildren(...signInCard(lastState));
}

function emailFailed(code: string): void {
  emailBusy = false;
  if (code === "hosted_link.unreachable") {
    emailError = null;
    emailOffline = true;
    rebuildSignInCard();
    if (lastState) show(lastState);
    return;
  }
  emailError = { key: EMAIL_ERRORS[code] ?? "sign_in.failed", browser: BROWSER_FALLBACK.has(code) };
  rebuildSignInCard();
}

async function sendCode(email: string, resend = false): Promise<void> {
  emailBusy = true;
  emailError = null;
  emailNote = "";
  rebuildSignInCard();
  const result = await window.skynetDesktop.emailStart(email);
  if (!result.ok) return emailFailed(result.code);
  emailBusy = false;
  emailStep = { kind: "code", email };
  emailNote = resend ? t("signin.resent") : "";
  rebuildSignInCard();
}

async function verifyCode(email: string, code: string, second?: { value: string; recovery: boolean }): Promise<void> {
  // The local route refuses a code under 6 characters with a bare 422, which would show the general error.
  if (code.length < 6) return emailFailed("desktop.invalid_code");
  emailBusy = true;
  emailError = null;
  emailNote = "";
  rebuildSignInCard();
  const result = await window.skynetDesktop.emailVerify({
    email,
    code,
    totpCode: second && !second.recovery ? second.value : undefined,
    recoveryCode: second?.recovery ? second.value : undefined,
  });
  // On success the main process opens the app; the card stays busy until then.
  if (result.ok) return;
  if (result.code === "desktop.two_factor_required") {
    emailBusy = false;
    emailStep = { kind: "second", email, code, recovery: false };
    return rebuildSignInCard();
  }
  emailFailed(result.code);
}

/** One input and its submit button in a form, so Return submits it. */
function emailForm(
  input: { type: string; placeholder: string; autocomplete: string; value: string; inputMode?: string; maxLength?: number; onInput?: (value: string) => void },
  submit: string,
  onSubmit: (value: string) => void,
): HTMLFormElement {
  const field = el("input", { className: "signin-input" });
  field.type = input.type;
  field.placeholder = input.placeholder;
  field.autocomplete = input.autocomplete as AutoFill;
  field.value = input.value;
  field.required = true;
  field.disabled = emailBusy;
  field.spellcheck = false;
  field.dir = "ltr";
  if (emailError) field.setAttribute("aria-describedby", "signin-error");
  if (input.inputMode) field.inputMode = input.inputMode;
  if (input.maxLength) field.maxLength = input.maxLength;
  if (input.onInput) field.addEventListener("input", () => input.onInput?.(field.value));
  const go = el("button", { className: "btn btn-primary btn-full", text: submit });
  go.type = "submit";
  go.disabled = emailBusy;
  if (emailBusy) go.prepend(el("span", { className: "spinner spinner-on-primary" }));
  const form = el("form", { className: "signin-form" });
  field.setAttribute("aria-label", input.placeholder);
  form.append(field);
  form.append(go);
  form.noValidate = true;
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const value = field.value.trim();
    if (emailBusy) return;
    if (!value || (input.type === "email" && !field.checkValidity())) {
      emailError = { key: input.type === "email" ? "signin.error.invalid_email" : "signin.error.missing_code", browser: false };
      return rebuildSignInCard();
    }
    onSubmit(value);
  });
  // Focus the field once the card is in the page.
  if (!emailBusy) requestAnimationFrame(() => field.isConnected && document.activeElement === document.body && field.focus());
  return form;
}

/** The consent line under the email button, with the Privacy Policy link. */
function legalNote(): HTMLElement {
  const [before, after = ""] = t("signin.legal", { privacy: "\u0000" }).split("\u0000");
  const link = el("a", { text: t("signin.privacy") });
  // The window-open handler sends https links to the default browser.
  link.href = PRIVACY_URL;
  link.target = "_blank";
  link.rel = "noreferrer";
  return el("p", { className: "signin-legal" }, [document.createTextNode(before), link, document.createTextNode(after)]);
}

function linkButton(label: string, onClick: () => void): HTMLButtonElement {
  const b = el("button", { className: "signin-link", text: label });
  b.type = "button";
  b.disabled = emailBusy;
  b.addEventListener("click", onClick);
  return b;
}

/** Browser status precedes the choices. Email feedback stays with its form. */
function signInCard(state: State): Node[] {
  const bridge = window.skynetDesktop;
  const nodes: Node[] = [];
  const notice = (text: string, error = false) => {
    const message = el("p", { className: error ? "signin-notice signin-error" : "signin-notice", text });
    if (error) {
      message.setAttribute("role", "alert");
      message.title = text;
    }
    nodes.push(message);
  };
  switch (state.signIn) {
    case "unavailable":
      notice(t("sign_in.unavailable"));
      return nodes;
    case "declined":
      notice(t("sign_in.declined"));
      break;
    case "failed":
      notice(state.error || t("sign_in.failed"), true);
      break;
  }
  const step = emailStep;
  const feedback = () => {
    if (!emailError) {
      if (emailNote) nodes.push(el("p", { className: "signin-hint", text: emailNote }));
      return;
    }
    const box = el("p", { className: "signin-error", text: t(emailError.key) });
    box.id = "signin-error";
    box.setAttribute("role", "alert");
    nodes.push(box);
    if (emailError.browser) {
      const browser = button(t("signin.continue"), "secondary", () => void bridge.signIn());
      browser.classList.add("btn-full");
      nodes.push(browser);
    }
  };
  if (step.kind === "email") {
    const google = el("button", { className: "btn btn-secondary btn-full btn-provider" });
    google.type = "button";
    google.disabled = emailBusy;
    google.innerHTML = GOOGLE_MARK;
    google.append(el("span", { text: t("signin.google") }));
    google.addEventListener("click", () => void bridge.signIn("google"));
    const github = el("button", { className: "btn btn-secondary btn-full btn-provider" });
    github.type = "button";
    github.disabled = emailBusy;
    github.innerHTML = GITHUB_MARK;
    github.append(el("span", { text: t("signin.github") }));
    github.addEventListener("click", () => void bridge.signIn("github"));
    nodes.push(google, github, el("div", { className: "signin-or", text: t("signin.or") }));
    nodes.push(
      emailForm(
        { type: "email", placeholder: t("signin.email_placeholder"), autocomplete: "email", value: emailDraft, onInput: (v) => (emailDraft = v) },
        t("signin.email_continue"),
        (email) => void sendCode(email),
      ),
      legalNote(),
    );
    feedback();
  } else {
    if (step.kind === "code") {
      const address = el("strong", { className: "signin-address", text: step.email });
      address.title = step.email;
      nodes.push(
        el("p", { className: "signin-step-text" }, [document.createTextNode(t("signin.code_sent") + " "), address]),
        emailForm(
          { type: "text", placeholder: t("signin.code_placeholder"), autocomplete: "one-time-code", value: "", inputMode: "numeric", maxLength: 12 },
          t("signin.code_verify"),
          (code) => void verifyCode(step.email, code),
        ),
      );
    } else {
      nodes.push(
        el("p", { className: "signin-step-text", text: t(step.recovery ? "signin.recovery_hint" : "signin.second_factor") }),
        emailForm(
          step.recovery
            ? { type: "text", placeholder: t("signin.recovery_placeholder"), autocomplete: "off", value: "", maxLength: 64 }
            : { type: "text", placeholder: t("signin.totp_placeholder"), autocomplete: "one-time-code", value: "", inputMode: "numeric", maxLength: 12 },
          t("signin.code_verify"),
          (value) => void verifyCode(step.email, step.code, { value, recovery: step.recovery }),
        ),
      );
    }
    feedback();
    const back = () => {
      emailStep = { kind: "email" };
      emailError = null;
      emailNote = "";
      rebuildSignInCard();
    };
    const links = [linkButton(t("signin.other_email"), back)];
    if (step.kind === "code") links.push(linkButton(t("signin.resend"), () => void sendCode(step.email, true)));
    else {
      links.push(
        linkButton(t(step.recovery ? "signin.use_totp" : "signin.use_recovery"), () => {
          emailStep = { ...step, recovery: !step.recovery };
          emailError = null;
          rebuildSignInCard();
        }),
      );
    }
    nodes.push(el("div", { className: "signin-links" }, links));
  }
  return nodes;
}

// The sign-in screen stays up while the browser sign-in runs ("waiting"); the
// first hosted check at startup is also "waiting" and keeps the setup view.
let onSignInScreen = false;
// The card is rebuilt only when what it shows changes, so a repeated state
// does not drop keyboard focus.
let signInCardKey = "";
// As in the Claude app, a signed-out window opens on the welcome step;
// "Get started" moves to the sign-in step for the rest of the session.
let welcomeDone = false;
let lastState: State | null = null;

const PROGRESS: Kind[] = ["checking", "starting", "ready"];
const isProgress = (state: State) =>
  PROGRESS.includes(state.kind) || (state.kind === "sign_in" && state.signIn === "waiting");

const shell = document.querySelector(".shell") as HTMLElement;
const setup = document.querySelector(".setup") as HTMLElement;

/** The window shows the no-connection page for this state. */
function showsOffline(state: State): boolean {
  return state.kind === "sign_in" && (state.signIn === "unreachable" || emailOffline);
}

/** The window shows the welcome step for this state. */
function showsWelcome(state: State): boolean {
  return state.kind === "sign_in" && state.signIn === "signed_out" && !welcomeDone;
}

/**
 * The first hosted check ("waiting") follows the startup timeline at once, so
 * the timeline stays up through it: the move to the welcome step then starts
 * from the timeline as it finished.
 */
function holdsTimeline(prev: State | null, next: State): boolean {
  return prev?.kind === "starting" && prev.timeline !== undefined && next.kind === "sign_in" && next.signIn === "waiting";
}

/** The setup view is on screen and the next state shows the welcome step. */
function movesToWelcome(prev: State | null, next: State, wasOnSignInScreen: boolean): boolean {
  return prev !== null && !wasOnSignInScreen && showsWelcome(next);
}

// The startup timeline's height, so the window keeps one height from startup through sign-in.
const WELCOME_HEIGHT = 368;
// The no-connection page with its game.
const OFFLINE_HEIGHT = 480;
const SIGN_IN_MIN_PADDING = 24;

/** The sign-in step's window height: the startup height, or more when its content needs the room. */
function signInHeight(): number {
  const get = (id: string) => document.getElementById(id) as HTMLElement;
  const pages = [get("signin-step")];
  const hidden = pages.map((page) => page.hidden);
  // A hidden page has no size. Both are restored before the browser paints.
  for (const page of pages) page.hidden = false;
  const span = (first: Element, last: Element) => last.getBoundingClientRect().bottom - first.getBoundingClientRect().top;
  const signIn = span(pages[0].firstElementChild as Element, get("signin-card"));
  pages.forEach((page, i) => (page.hidden = hidden[i]));
  return Math.max(WELCOME_HEIGHT, signIn + 2 * SIGN_IN_MIN_PADDING);
}

// A view transition skips itself when the window size changes, so a page change
// waits until the window stops resizing for this long.
const RESIZE_WAIT_MS = 120;

function afterResize(then: () => void): void {
  const done = () => {
    window.removeEventListener("resize", wait);
    then();
  };
  let timer = setTimeout(done, RESIZE_WAIT_MS);
  const wait = () => {
    clearTimeout(timer);
    timer = setTimeout(done, RESIZE_WAIT_MS);
  };
  window.addEventListener("resize", wait);
}
// While the move waits, render() only keeps the latest state.
let moving = false;

/** Move from the setup view to the welcome step with a view transition (onboarding.css). */
function moveToWelcome(): void {
  moving = true;
  void window.skynetDesktop.fit(WELCOME_HEIGHT);
  afterResize(() => {
    const update = () => {
      moving = false;
      show(lastState as State);
    };
    // A state that came in while the move waited, such as an error, cuts as before.
    if (showsWelcome(lastState as State)) document.startViewTransition(update);
    else update();
  });
}

function render(state: State): void {
  const prev = lastState;
  lastState = state;
  // A new hosted state from the main process replaces what the failed email step found.
  if (state.kind !== prev?.kind || state.signIn !== prev?.signIn) emailOffline = false;
  endOfflineRetry();
  if (endRetry) return endRetry();
  if (moving || retrying || holdsTimeline(prev, state)) return;
  if (typeof document.startViewTransition === "function" && movesToWelcome(prev, state, onSignInScreen)) return moveToWelcome();
  show(state);
}

// These failures show only their error line: the failed step already names the problem.
const BARE_FAILURES: State["kind"][] = ["image_missing", "error"];

function show(state: State): void {
  tick = null;
  frame = null;
  document.body.dataset.state = state.kind;
  onSignInScreen = state.kind === "sign_in" && (state.signIn !== "waiting" || onSignInScreen);
  document.body.toggleAttribute("data-signin", onSignInScreen);
  (document.getElementById("signin") as HTMLElement).hidden = !onSignInScreen;
  setup.hidden = onSignInScreen;
  if (onSignInScreen) {
    // Without a connection no sign-in can work, so the window shows only the no-connection page.
    const offline = showsOffline(state);
    const welcome = !offline && state.signIn === "signed_out" && !welcomeDone;
    const offlineAppears = offline && offlinePage.hidden;
    if (offline) offlinePage.hidden = false;
    (document.getElementById("welcome") as HTMLElement).hidden = !welcome;
    (document.getElementById("signin-step") as HTMLElement).hidden = welcome || offline;
    const key = `${state.signIn}:${state.error ?? ""}`;
    if (key !== signInCardKey) {
      signInCardKey = key;
      (document.getElementById("signin-card") as HTMLElement).replaceChildren(...signInCard(state));
    }
    // The button describes the page, so a screen reader reads why the page changed.
    // With the game, the page itself takes the focus: Space on the button would not jump.
    if (!offline) endOfflinePage();
    else if (offlineAppears) startOfflinePage();
    if (offlineAppears) (offlineGame ? offlinePage : offlineRetry).focus();
    void window.skynetDesktop.fit(offlineGame ? OFFLINE_HEIGHT : welcome || offline ? WELCOME_HEIGHT : signInHeight());
    return;
  }
  signInCardKey = "";
  endOfflinePage();
  if (bootPhase === "pending" && (state.kind === "checking" || state.kind === "starting")) {
    bootPhase = "intro";
    setTimeout(() => {
      bootPhase = "done";
      revealAt = Date.now();
      if (lastState?.kind === "checking" || lastState?.kind === "starting") render(lastState);
    }, BOOT_HOLD_MS);
  }
  document.body.toggleAttribute("data-progress", isProgress(state));
  const failed = FAILURES.includes(state.kind);
  document.body.toggleAttribute("data-failed", failed);
  const timeline: Timeline | null =
    isProgress(state) || failed
      ? (state.timeline ?? { steps: startupSteps(navigator.platform).map((name) => ({ name })), firstLaunch: false })
      : null;
  // The startup timeline fills the whole window, edge to edge.
  document.body.toggleAttribute("data-starting", timeline !== null);
  const lead = `${state.kind}.body`;
  const message = [
    el("h1", { text: t(`${state.kind}.title`) }),
    ...(lead in en ? [el("p", { className: "lead", text: t(lead) })] : []),
  ];
  const intro = document.getElementById("intro") as HTMLDivElement;
  // The timeline says what is happening, and a failure shows under its step.
  intro.hidden = timeline !== null;
  intro.replaceChildren(...(timeline ? [] : message));
  let body = panelBody(state);
  if (timeline) {
    const step = failed ? failedStep(state.kind, timeline) : null;
    const bare = step !== null && BARE_FAILURES.includes(state.kind);
    const failure = failed ? { step, detail: el("div", { className: "tl-error-body" }, bare ? body : [...message, ...body]) } : null;
    body = [timelinePanel(timeline, failure)];
  }
  const panel = document.getElementById("panel") as HTMLDivElement;
  panel.hidden = body.length === 0;
  panel.replaceChildren(...body);
}

for (const node of document.querySelectorAll<HTMLElement>("[data-i18n]")) {
  node.textContent = t(node.dataset.i18n as string);
}

// The code step and an error change the card's height after the page is up.
new ResizeObserver(() => {
  if (moving || !onSignInScreen || (document.getElementById("signin-step") as HTMLElement).hidden) return;
  void window.skynetDesktop.fit(signInHeight());
}).observe(document.getElementById("signin-card") as HTMLElement);

// The window takes the height of the content, so no screen shows empty space.
new ResizeObserver(() => {
  // During a move the window animates to the next page's height; a setup fit would restart that.
  if (setup.hidden || moving) return;
  const style = getComputedStyle(shell);
  void window.skynetDesktop.fit(setup.offsetHeight + parseFloat(style.paddingTop) + parseFloat(style.paddingBottom));
}).observe(setup);

mountWordmark(document.getElementById("welcome-wordmark") as HTMLElement);
(document.getElementById("welcome-title") as HTMLElement).setAttribute("aria-label", `Skynet ${t("welcome.for_system")}`);
mountWordmarkPhrase(document.getElementById("signin-wordmark") as HTMLElement, "SIGN IN TO SKYNET");
document.getElementById("welcome-start")?.addEventListener("click", () => {
  welcomeDone = true;
  if (!lastState || moving) return;
  moving = true;
  void window.skynetDesktop.fit(signInHeight());
  // The window grows first, then the sign-in page slides in from the right (onboarding.css).
  afterResize(() => {
    moving = false;
    const update = () => show(lastState as State);
    if (document.startViewTransition) document.startViewTransition(update);
    else update();
  });
});

// The web app's offline game (frontend/src/shared/layout/offline-screen.tsx).
const offlinePage = document.getElementById("offline") as HTMLElement;
let offlineGame: Game | null = null;

function pixelSvg(): SVGSVGElement {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("shape-rendering", "crispEdges");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("fill", "currentColor");
  svg.append(path);
  return svg;
}

/** Text in square pixels, with the words themselves for a screen reader. */
function pixelText(host: HTMLElement, text: string, look: Look): void {
  const svg = pixelSvg();
  host.append(el("span", { className: "sr-only", text }), svg);
  showPixels(svg, text, look);
}

const offlineFace = pixelSvg();
(document.getElementById("offline-face") as HTMLElement).append(offlineFace);
let stopFace = () => {};
pixelText(document.getElementById("offline-title") as HTMLElement, t("offline.title"), "title");
pixelText(document.getElementById("offline-body") as HTMLElement, t("offline.body"), "text");
(document.getElementById("offline-hint") as HTMLElement).textContent = t("offline.hint");
const offlineOver = document.getElementById("offline-over") as HTMLElement;
offlineOver.setAttribute("aria-hidden", "true");
pixelText(offlineOver, t("offline.over"), "wide");
const offlineRestart = document.getElementById("offline-restart") as HTMLButtonElement;
offlineRestart.setAttribute("aria-label", t("offline.again"));
offlineRestart.addEventListener("click", () => offlineGame?.restart());
let endSpin = () => {};

/** Show the words and the button over the field where a run ended. */
function showOver(over: boolean): void {
  offlineOver.hidden = !over;
  offlineRestart.hidden = !over;
  (document.getElementById("offline-status") as HTMLElement).textContent = over ? t("offline.over") : "";
  endSpin();
  if (!over) return;
  const svg = pixelSvg();
  offlineRestart.replaceChildren(svg);
  endSpin = spinRestart(svg);
}

function startOfflinePage(): void {
  stopFace = showFace(offlineFace);
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const canvas = document.getElementById("offline-game") as HTMLCanvasElement;
  canvas.setAttribute("aria-label", t("offline.game"));
  offlineGame = startGame(offlinePage, canvas, ({ status, night }) => {
    // A change of day or night does not start the button's turn again.
    if ((status === "over") === offlineOver.hidden) showOver(status === "over");
    offlinePage.classList.toggle("is-night", night);
  });
}

/** Hides the page and stops all that moves on it, so that the next connection loss starts it new. */
function endOfflinePage(): void {
  offlinePage.hidden = true;
  stopFace();
  offlineGame?.destroy();
  offlineGame = null;
  showOver(false);
  offlinePage.classList.remove("is-night");
}

window.addEventListener("keydown", (event) => offlineGame?.keyDown(event));
window.addEventListener("keyup", (event) => offlineGame?.keyUp(event));
window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => offlineGame?.repaint());

// "Try again" on the no-connection page. On an unreachable link check it asks
// hosted again; after a failed email step it goes back to the sign-in page.
const offlineRetry = document.getElementById("offline-retry") as HTMLButtonElement;
const offlineRetryLabel = document.createElement("span");
offlineRetry.append(offlineRetryLabel);
pixelText(offlineRetryLabel, t("action.retry"), "button");
// The sign-in call returns before the check ends, so the button stays busy
// until the main process sends the check's result as a new state.
let offlineRetryAt = 0;

/** Ends the busy "Try again" look, once it showed for RETRY_MIN_MS. */
function endOfflineRetry(): void {
  if (!offlineRetryAt) return;
  const wait = offlineRetryAt + RETRY_MIN_MS - Date.now();
  offlineRetryAt = 0;
  setTimeout(() => {
    offlineRetry.disabled = false;
    offlineRetry.querySelector(".spinner")?.remove();
    // Disabling the focused button moved focus to the body; a failed retry gives it back.
    if (offlineRetry.offsetParent && document.activeElement === document.body) (offlineGame ? offlinePage : offlineRetry).focus();
  }, Math.max(0, wait));
}

offlineRetry.addEventListener("click", () => {
  if (!lastState || offlineRetry.disabled) return;
  emailOffline = false;
  if (lastState.signIn !== "unreachable") {
    show(lastState);
    // The card's own focus ran while the page was hidden.
    return document.querySelector<HTMLInputElement>("#signin-card input")?.focus();
  }
  offlineRetry.disabled = true;
  offlineRetryLabel.prepend(el("span", { className: "spinner" }));
  offlineRetryAt = Date.now();
  void window.skynetDesktop.signIn().catch(endOfflineRetry);
});

window.skynetDesktop.onState(render);
void window.skynetDesktop.getState().then(render);
