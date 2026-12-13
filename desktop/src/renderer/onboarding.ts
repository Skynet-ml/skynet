import en from "./locales/en.json";
import { runningView, stepPhase, stepTime as formatStepTime, type Timeline } from "./timeline";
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
  | "no_cli"
  | "cli_too_old"
  | "not_logged_in"
  | "rate_capped"
  | "starting"
  | "sign_in"
  | "ready"
  | "error";

interface Cli {
  id: "claude" | "codex";
  path: string | null;
  version: string | null;
  minVersion: string;
  versionOk: boolean;
  loggedIn: boolean | null;
  loginCommand: string;
  upgradeCommand: string;
}

interface State {
  kind: Kind;
  clis: Cli[];
  runtime: { macos: string; macosOk: boolean; path: string | null; running: boolean; error: string | null } | null;
  resetAt?: string;
  limitMessage?: string;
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
  continueAnyway(): Promise<void>;
  chooseCopy(choice: "keep" | "replace" | "empty"): Promise<void>;
  copy(text: string): Promise<void>;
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

const CLI_NAMES: Record<Cli["id"], string> = { claude: "Claude Code", codex: "Codex CLI" };
const INSTALL_COMMANDS: Record<Cli["id"], string> = {
  claude: "npm install -g @anthropic-ai/claude-code",
  codex: "npm install -g @openai/codex",
};

// The whole startup window is English in every system language, like the Claude
// app. The web app inside the window still follows the user's language.
const PRIVACY_URL = "https://skynetml.com/privacy";

function t(key: string, vars: Record<string, string> = {}): string {
  const text = en[key as keyof typeof en] ?? key;
  return text.replace(/\{(\w+)\}/g, (_, name: string) => vars[name] ?? "");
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

/** A shell command with a copy button. Commands stay left-to-right in Hebrew too. */
function command(text: string, label?: string): HTMLElement {
  const copy = button(t("action.copy"), "secondary", () => {
    void window.skynetDesktop.copy(text);
    copy.textContent = t("action.copied");
    setTimeout(() => (copy.textContent = t("action.copy")), 1500);
  });
  copy.classList.add("btn-small");
  const row = el("div", { className: "cmd" }, [el("code", { text, dir: "ltr" }), copy]);
  return label ? el("div", { className: "cmd-group" }, [el("div", { className: "cmd-label", text: label }), row]) : row;
}

const ICONS = {
  copy: [
    "M8 8h11a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H9a1 1 0 0 1-1-1z",
    "M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3",
  ],
  check: ["M20 6 9 17l-5-5"],
  folder: ["M3 6a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"],
};

function icon(paths: string[]): SVGSVGElement {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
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
 * The error text with two icon buttons on its side: copy the error and the log
 * tails as one report to paste into a coding agent, and open the logs folder.
 */
function errorBox(error: string, bridge: Bridge): HTMLElement {
  const copy = iconButton(t("action.copy_logs"), ICONS.copy, (b) => {
    void bridge.copyLogs().then(() => {
      b.replaceChildren(icon(ICONS.check));
      b.dataset.tip = t("action.copied");
      setTimeout(() => {
        b.replaceChildren(icon(ICONS.copy));
        b.dataset.tip = t("action.copy_logs");
      }, 1500);
    });
  });
  const open = iconButton(t("action.logs"), ICONS.folder, () => void bridge.openLogs());
  // The error text is English, so the box keeps the left-to-right layout in Hebrew too.
  return el("div", { className: "error-box", dir: "ltr" }, [
    el("pre", { className: "error-text", text: error }),
    el("div", { className: "error-tools" }, [copy, open]),
  ]);
}

type RowStatus = "ok" | "fail" | "active" | "pending";

const CHECK_ORDER: Kind[][] = [
  ["macos_too_old", "runtime_stopped"],
  ["no_cli", "cli_too_old"],
  ["not_logged_in"],
  ["rate_capped"],
  ["starting", "error", "image_missing", "copy_docker_stopped", "copy_docker_missing", "copy_ask", "copy_failed"],
];

function rowStatuses(state: State): { key: string; status: RowStatus }[] {
  const keys = ["check.runtime", "check.cli", "check.login", "check.limits", "check.stack"];
  // The checklist covers only the build; the account has its own sign-in screen.
  const built = state.kind === "sign_in" || state.kind === "ready";
  const at = CHECK_ORDER.findIndex((kinds) => kinds.includes(state.kind));
  return keys.map((key, i) => {
    if (state.kind === "checking") return { key, status: i === 0 ? "active" : "pending" };
    if (built || i < at) return { key, status: "ok" };
    if (i === at) return { key, status: state.kind === "starting" ? "active" : "fail" };
    return { key, status: "pending" };
  });
}

const STEP_ICONS: Record<RowStatus, string[]> = {
  ok: ["M3 11.4Q6.6 12.4 9.1 18.3C12.2 12.8 16.2 7.7 21 5.3", "M14.8 17.8Q17 14.1 20.4 12"],
  active: ["M20.5 12a8.5 8.5 0 1 1-8.5-8.5M16.6 4.8a8.5 8.5 0 0 1 2.6 2.6", "M12 12h.01"],
  pending: ["M16 12a4 4 0 1 1-8 0a4 4 0 1 1 8 0Z"],
  fail: ["M10 4.9Q12 1.5 14 4.9L21.3 17.5Q22.9 20.5 19.4 20.5H4.6Q1.1 20.5 2.7 17.5Z", "M12 9v4.4M12 16.9v.1"],
};

function stepIcon(status: RowStatus | "done", className: "dot" | "tl-icon"): SVGSVGElement {
  const mark = icon(STEP_ICONS[status === "done" ? "ok" : status]);
  mark.classList.add(className);
  return mark;
}

function renderChecklist(state: State): void {
  const list = document.getElementById("checklist") as HTMLOListElement;
  list.replaceChildren(
    ...rowStatuses(state).map(({ key, status }) => {
      const row = el("li", { className: `check check-${status}` }, [
        stepIcon(status, "dot"),
        el("span", { className: "check-label", text: t(key) }),
      ]);
      if (status === "active" || status === "fail") row.setAttribute("aria-current", "step");
      if (status === "fail") row.setAttribute("aria-describedby", "intro");
      return row;
    }),
  );
}

// The running step's clock and bar update from here; render() replaces it.
let tick: (() => void) | null = null;
setInterval(() => tick?.(), 250);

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

function timelinePanel(timeline: Timeline): HTMLElement {
  const updates: ((now: number) => void)[] = [];

  // Every step has a bar, like a stack of tqdm lines: full when done, empty
  // while it waits, and filling with the clock while it runs.
  const rows = timeline.steps.map((step, index) => {
    const phase = stepPhase(step);
    const time = el("span", { className: "tl-time", dir: "ltr" });
    const fill = el("div", { className: "tl-fill" });
    const row = el("li", { className: `tl-step tl-${phase}` }, [
      stepIcon(phase, "tl-icon"),
      el("span", { className: "tl-label", text: t(`step.${step.name}`) }),
      el("div", { className: "tl-bar" }, [fill]),
      time,
    ]);
    row.style.setProperty("--i", String(index));
    const estimate = step.estimateMs;
    if (phase === "done") {
      time.textContent = stepTime(step.durationMs as number);
      fill.style.inlineSize = "100%";
    }
    if (phase === "pending" && estimate !== undefined) time.textContent = `~${stepTime(estimate)}`;
    if (phase !== "active") return row;

    row.setAttribute("aria-current", "step");
    const startedAt = step.startedAt as number;
    // A step too short or without an estimate keeps an empty bar; past its
    // estimate the bar turns to a broken line (onboarding.css).
    if (estimate !== undefined && runningView(0, estimate, seconds).fill) {
      updates.push((now) => {
        fill.style.inlineSize = `${Math.min(100, Math.max(0, ((now - startedAt) / estimate) * 100))}%`;
      });
    }
    updates.push((now) => {
      const view = runningView(now - startedAt, estimate, seconds);
      time.textContent = view.time;
      row.classList.toggle("tl-over", view.over);
    });
    return row;
  });

  tick = () => {
    const now = Date.now();
    for (const update of updates) update(now);
  };
  tick();

  const card = el("div", { className: "timeline" });
  // The clock changes every second; screen readers hear the checklist, not every tick.
  card.setAttribute("aria-live", "off");
  card.append(el("ol", { className: "tl-steps" }, rows));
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

function formatReset(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeStyle: "short" }).format(date);
}

function panelBody(state: State): Node[] {
  const bridge = window.skynetDesktop;
  const recheck = button(t("action.recheck"), "primary", () => void bridge.recheck());
  const nodes: Node[] = [];
  const actions = (...buttons: HTMLButtonElement[]) => el("div", { className: "actions" }, buttons);

  switch (state.kind) {
    case "checking":
      break;
    case "macos_too_old":
      if (state.runtime?.macos) nodes.push(el("pre", { className: "detail", text: `macOS ${state.runtime.macos}`, dir: "ltr" }));
      nodes.push(actions(recheck));
      break;
    case "runtime_stopped":
      if (state.runtime?.error) nodes.push(el("pre", { className: "detail", text: state.runtime.error, dir: "ltr" }));
      nodes.push(actions(recheck));
      break;
    case "image_missing":
      nodes.push(errorBox(state.error ?? "", bridge));
      nodes.push(actions(recheck));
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
    case "no_cli":
      for (const id of ["claude", "codex"] as const) nodes.push(command(INSTALL_COMMANDS[id], CLI_NAMES[id]));
      nodes.push(actions(recheck));
      break;
    case "cli_too_old":
      for (const cli of state.clis.filter((c) => c.path && !c.versionOk)) {
        const found = t("cli_too_old.found", { cli: CLI_NAMES[cli.id], version: cli.version ?? "?", min: cli.minVersion });
        nodes.push(command(cli.upgradeCommand, found));
      }
      nodes.push(actions(recheck));
      break;
    case "not_logged_in":
      for (const cli of state.clis.filter((c) => c.versionOk && c.loggedIn !== true)) {
        const label = cli.id === "codex" ? t("not_logged_in.codex", { cli: CLI_NAMES.codex }) : CLI_NAMES[cli.id];
        nodes.push(command(cli.loginCommand, label));
      }
      nodes.push(actions(recheck));
      break;
    case "rate_capped":
      if (state.resetAt) nodes.push(el("p", { className: "reset", text: t("rate_capped.reset", { time: formatReset(state.resetAt) }) }));
      if (state.limitMessage) nodes.push(el("pre", { className: "detail", text: state.limitMessage, dir: "auto" }));
      nodes.push(actions(button(t("rate_capped.continue"), "primary", () => void bridge.continueAnyway()), button(t("action.recheck"), "secondary", () => void bridge.recheck())));
      break;
    case "starting":
      if (state.timeline) nodes.push(timelinePanel(state.timeline));
      break;
    // The first hosted check shows the finished checklist; every other
    // sign-in step has its own screen (signInCard).
    case "sign_in":
    case "ready":
      break;
    case "error":
      nodes.push(errorBox(state.error ?? "", bridge));
      nodes.push(
        el("div", { className: "actions actions-full" }, [
          button(t("action.retry"), "primary", () => void bridge.recheck()),
        ]),
      );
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

// Error codes from the hosted email sign-in; any other code shows the general text.
const EMAIL_ERRORS: Record<string, string> = {
  "accounts.invalid_email": "signin.error.invalid_email",
  "desktop.email_unavailable": "signin.error.email_unavailable",
  "desktop.invalid_code": "signin.error.invalid_code",
  "accounts.invalid_second_factor": "signin.error.invalid_second_factor",
  "desktop.too_many_links": "signin.error.too_many_links",
  "rate_limit.exceeded": "signin.error.rate_limited",
  "hosted_link.unreachable": "sign_in.unreachable",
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
    case "waiting":
      nodes.push(el("p", { className: "signin-notice signin-waiting" }, [el("span", { className: "spinner" }), document.createTextNode(t("signin.waiting"))]));
      break;
    case "declined":
    case "unreachable":
      notice(t(`sign_in.${state.signIn}`), state.signIn === "unreachable");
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
// first hosted check at startup is also "waiting" and keeps the checklist.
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

function render(state: State): void {
  lastState = state;
  tick = null;
  document.body.dataset.state = state.kind;
  onSignInScreen = state.kind === "sign_in" && (state.signIn !== "waiting" || onSignInScreen);
  document.body.toggleAttribute("data-signin", onSignInScreen);
  (document.getElementById("signin") as HTMLElement).hidden = !onSignInScreen;
  setup.hidden = onSignInScreen;
  if (onSignInScreen) {
    const welcome = state.signIn === "signed_out" && !welcomeDone;
    (document.getElementById("welcome") as HTMLElement).hidden = !welcome;
    (document.getElementById("signin-step") as HTMLElement).hidden = welcome;
    const key = `${state.signIn}:${state.error ?? ""}`;
    if (key !== signInCardKey) {
      signInCardKey = key;
      (document.getElementById("signin-card") as HTMLElement).replaceChildren(...signInCard(state));
    }
    return;
  }
  signInCardKey = "";
  if (bootPhase === "pending" && state.kind === "starting" && state.timeline) {
    bootPhase = "intro";
    setTimeout(() => {
      bootPhase = "done";
      revealAt = Date.now();
      if (lastState?.kind === "starting") render(lastState);
    }, BOOT_HOLD_MS);
  }
  document.body.toggleAttribute("data-progress", isProgress(state));
  // The startup timeline fills the whole window, edge to edge.
  document.body.toggleAttribute("data-starting", state.kind === "starting" && state.timeline !== undefined);
  renderChecklist(state);
  // The startup timeline already lists every step, so the checklist would repeat it.
  (document.getElementById("checklist") as HTMLOListElement).hidden = state.kind === "starting";
  const lead = `${state.kind}.body`;
  const intro = document.getElementById("intro") as HTMLDivElement;
  // Progress screens show only the brand and the timeline; the timeline says what is happening.
  intro.hidden = isProgress(state);
  intro.replaceChildren(
    el("h1", { text: t(`${state.kind}.title`) }),
    ...(lead in en ? [el("p", { className: "lead", text: t(lead) })] : []),
  );
  const body = panelBody(state);
  const panel = document.getElementById("panel") as HTMLDivElement;
  panel.hidden = body.length === 0;
  panel.replaceChildren(...body);
}

for (const node of document.querySelectorAll<HTMLElement>("[data-i18n]")) {
  node.textContent = t(node.dataset.i18n as string);
}

// The window takes the height of the content, so no screen shows empty space.
// The sign-in screen has a fixed size instead (SIGN_IN_SIZE in the main process).
new ResizeObserver(() => {
  if (setup.hidden) return;
  const style = getComputedStyle(shell);
  void window.skynetDesktop.fit(setup.offsetHeight + parseFloat(style.paddingTop) + parseFloat(style.paddingBottom));
}).observe(setup);

mountWordmark(document.getElementById("welcome-wordmark") as HTMLElement);
mountWordmarkPhrase(document.getElementById("signin-wordmark") as HTMLElement, "SIGN IN TO SKYNET");
document.getElementById("welcome-start")?.addEventListener("click", () => {
  welcomeDone = true;
  if (!lastState) return;
  const state = lastState;
  // The sign-in page slides in from the right (onboarding.css).
  if (document.startViewTransition) document.startViewTransition(() => render(state));
  else render(state);
});

window.skynetDesktop.onState(render);
void window.skynetDesktop.getState().then(render);
