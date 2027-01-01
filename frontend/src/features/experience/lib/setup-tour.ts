/*
 * The setup's tour: after the language, the setup leaves its full-screen
 * panel and walks the real app, one stop per part worth knowing. A stop that
 * owns a setting asks it right in its card. Pure data, so a contract test can
 * check every anchor and every message key without a browser.
 */

import type { ColorTheme } from "@/shared/lib/color-theme";
import type { MessageKey } from "@/shared/lib/messages";
import { isGeneralistAgentEnabled } from "@/shared/lib/generalist-flag";
import type { ModelDataPolicy } from "@/shared/types/api";

import type { IntakeAnswers, IntakeLlmPhase } from "./intake";

/** The settings the tour asks; the language is asked before it, full screen. */
export type SetupQuestion = "theme" | IntakeLlmPhase;

export interface SetupStop {
  id: string;
  /** The `data-setup` anchor the spotlight frames; a missing one centers the card. */
  anchor: string;
  title: MessageKey;
  /** A line under the title; a stop whose answers explain themselves has none. */
  body?: MessageKey;
  /** The Mac app's line, where the web line is not true there. */
  localBody?: MessageKey;
  /** The title and line for a build without the agent, where no chat starts a run. */
  noAgentTitle?: MessageKey;
  noAgentBody?: MessageKey;
  question?: SetupQuestion;
  /**
   * The Settings tab that holds this stop's setting: the stop opens it and
   * frames the real control, and the card's answer drives that control. A
   * stop without a question leaves the framed controls to the user.
   */
  settings?: string;
  /** The sidebar list this stop shows; the others show the optimizations. */
  sidebar?: "chats";
  /** The card sits wide above the anchor instead of beside it. */
  above?: boolean;
  /** Shown only after the user chose to bring their own model key. */
  byokOnly?: boolean;
  /** Left out of the Mac app, which runs only on the signed-in CLIs. */
  webOnly?: boolean;
  /** Only in the Mac app (local mode), where runs use the user's CLI subscriptions. */
  localOnly?: boolean;
  /** Only in a build that ships the agent, which owns the chats. */
  agentOnly?: boolean;
}

/*
 * The setup does not ask for the level: an empty account cannot show what
 * each level changes, so new users start at the default and change it in
 * Settings. The last stop is the New row. Finishing opens a new
 * chat, where a new optimization starts. Without the agent it opens the
 * submit page, so the stop says New optimization.
 */
export const SETUP_STOPS: readonly SetupStop[] = [
  {
    id: "theme",
    anchor: "dashboard",
    title: "experience.setup.theme.title",
    question: "theme",
    above: true,
  },
  // The chats come first, as the sidebar opens on them; the optimizations follow.
  {
    id: "chats",
    anchor: "chats",
    title: "experience.setup.chats.title",
    body: "experience.setup.chats.body",
    sidebar: "chats",
    agentOnly: true,
  },
  {
    id: "runs",
    anchor: "runs",
    title: "experience.setup.runs.title",
    body: "experience.setup.runs.body",
  },
  // The Mac app's agents, as T3 Code's welcome sets them up: the CLIs on this
  // Mac, which to use, and Add provider. Its card holds the list, beside the chats.
  {
    id: "agents",
    anchor: "agent",
    title: "experience.setup.agents.title",
    body: "experience.setup.agents.body",
    localOnly: true,
  },
  // The Mac app's answer to billing: the CLIs whose subscriptions pay for the runs.
  {
    id: "subscriptions",
    anchor: "cli-subscriptions",
    settings: "clis",
    title: "experience.setup.subscriptions.title",
    body: "experience.setup.subscriptions.body",
    localOnly: true,
  },
  {
    id: "billing",
    anchor: "wallet",
    settings: "billing",
    title: "experience.intake.billing.title",
    body: "experience.intake.billing.hint",
    question: "billing",
    webOnly: true,
  },
  // Right after the billing answer it follows from, so the key lands while it is in mind.
  {
    id: "providers",
    anchor: "model-keys",
    settings: "providers",
    title: "experience.setup.providers.title",
    body: "experience.setup.providers.body",
    byokOnly: true,
    webOnly: true,
  },
  // The policy routes only managed model calls, which the Mac app does not make.
  {
    id: "privacy",
    anchor: "model-privacy",
    settings: "privacy",
    title: "experience.intake.privacy.title",
    question: "privacy",
    webOnly: true,
  },
  // The stops below ask nothing: the user sets the real controls, or not, and continues.
  {
    id: "connectors",
    anchor: "connectors",
    settings: "connectors",
    title: "experience.setup.connectors.title",
    body: "experience.setup.connectors.body",
    localBody: "experience.setup.connectors.body_local",
  },
  {
    id: "notifications",
    anchor: "notification-grid",
    settings: "notifications",
    title: "experience.setup.notifications.title",
    body: "experience.setup.notifications.body",
  },
  {
    id: "trust",
    anchor: "agent",
    title: "experience.intake.trust.title",
    body: "experience.intake.trust.hint",
    question: "trust",
  },
  // The Mac app's import, as T3 Code's welcome ends: the folders where the CLIs already have chats.
  {
    id: "projects",
    anchor: "chats",
    title: "experience.setup.projects.title",
    body: "experience.setup.projects.body",
    sidebar: "chats",
    localOnly: true,
    agentOnly: true,
  },
  {
    id: "start",
    anchor: "new-chat",
    title: "experience.setup.start.title",
    body: "experience.setup.start.body",
    noAgentTitle: "experience.setup.start.no_agent_title",
    noAgentBody: "experience.setup.start.no_agent_body",
  },
];

/**
 * The stops this user walks: the key stop only follows a "my own key" answer,
 * the Mac app asks no billing or privacy question, only the Mac app has the
 * subscriptions stop, and the Mac app shows its own line where one exists. A
 * build without the agent has no chats, so it skips their stop and shows the
 * no-agent copy.
 *
 * Args:
 *   billing: The user's billing answer.
 *   local: Whether this is the Mac app (local mode).
 *   agent: Whether this build ships the generalist agent.
 *
 * Returns:
 *   The stops, in order.
 */
export function setupStops(
  billing: IntakeAnswers["billing"],
  local = false,
  agent = isGeneralistAgentEnabled(),
): readonly SetupStop[] {
  return SETUP_STOPS.filter(
    (s) =>
      !(local && s.webOnly) &&
      !(!local && s.localOnly) &&
      !(!agent && s.agentOnly) &&
      (!s.byokOnly || billing === "byok"),
  ).map((s) => {
    const stop = local && s.localBody ? { ...s, body: s.localBody } : s;
    return !agent && s.noAgentTitle
      ? { ...stop, title: s.noAgentTitle, body: s.noAgentBody ?? stop.body }
      : stop;
  });
}

const BILLING_OPTIONS: ReadonlyArray<{
  value: IntakeAnswers["billing"];
  label: MessageKey;
  description: MessageKey;
}> = [
  {
    value: "platform",
    label: "experience.intake.q3.billing.platform",
    description: "experience.intake.billing.platform_description",
  },
  {
    value: "byok",
    label: "experience.intake.q3.billing.byok",
    description: "experience.intake.billing.byok_description",
  },
];

/*
 * The billing answers the web app offers: credits and an own key. The Mac app
 * asks no billing question, because it runs only on the signed-in CLIs.
 */
export function billingChoices(): typeof BILLING_OPTIONS {
  return BILLING_OPTIONS;
}

/** The theme stop's answers, in the order Settings shows them; labels are Settings' own. */
export const THEME_OPTIONS: ReadonlyArray<{
  value: ColorTheme;
  label: MessageKey;
  description: MessageKey;
}> = [
  {
    value: "system",
    label: "settings.account.theme.system",
    description: "experience.setup.theme.system_description",
  },
  {
    value: "light",
    label: "settings.account.theme.light",
    description: "experience.setup.theme.light_description",
  },
  {
    value: "dark",
    label: "settings.account.theme.dark",
    description: "experience.setup.theme.dark_description",
  },
];

/**
 * Where a setup that left the page picks up (a sign-in for Slack or a
 * connector, a language switch's reload): the stop it was on, or the first
 * one when that stop is gone.
 */
export function resumeStopIndex(stops: readonly SetupStop[], stored: string | undefined): number {
  return Math.max(
    0,
    stops.findIndex((s) => s.id === stored),
  );
}

/**
 * Sent on `window` when a setup answer belongs to a setting Settings shows,
 * so the open control takes it (and saves it) as if the user had set it there.
 */
export const SETUP_SETTING_EVENT = "setup-setting";

export type SetupSettingDetail = { privacy: ModelDataPolicy };

export function anchorSelector(anchor: string): string {
  return `[data-setup="${anchor}"]`;
}

/** Controls that own their arrow keys, so the setup never steals them. */
const ARROW_OWNERS =
  'input, textarea, select, [contenteditable="true"], [role="radio"], [role="tab"], [role="slider"], [role="menu"], [role="menuitem"], [role="listbox"], [role="option"], [role="combobox"], [role="spinbutton"]';

/**
 * The step a key press asks the setup for: 1 forward, -1 back, 0 none. The
 * arrow that points the reading direction goes forward, so the two swap in a
 * right-to-left language, like the card's own arrow buttons.
 *
 * Args:
 *   event: The key press, with `target` the element it reached.
 *   rtl: Whether the active language reads right to left.
 *
 * Returns:
 *   The step, or 0 when the key is not a bare side arrow, a control owns it,
 *   or a handler that ran first already took it (`defaultPrevented`).
 */
export function arrowStep(
  event: Pick<
    KeyboardEvent,
    "key" | "altKey" | "ctrlKey" | "metaKey" | "shiftKey" | "target" | "defaultPrevented"
  >,
  rtl: boolean,
): -1 | 0 | 1 {
  if (event.defaultPrevented) return 0;
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return 0;
  if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return 0;
  const target = event.target as { closest?: (selector: string) => unknown } | null;
  if (target?.closest?.(ARROW_OWNERS)) return 0;
  return (event.key === "ArrowRight") !== rtl ? 1 : -1;
}
