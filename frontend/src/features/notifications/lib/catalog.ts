/*
 * The notification events and channels as the client sees them, mirroring
 * the backend's `core/notifications/catalog.py`. Pure (type imports only) so
 * the item wording and the grid rules can be unit tested without a browser.
 */

import type {
  LocalNotificationChannels,
  NotificationChannel,
  NotificationEventType,
  NotificationGridEvent,
  NotificationHeldChannel,
  NotificationItem,
} from "@/shared/lib/api";
import type { MessageKey } from "@/shared/lib/messages";

export type GridEventType = NotificationGridEvent;

/** Grid row order: what needs the user first, product news last. */
export const EVENT_TYPES: readonly GridEventType[] = [
  "budget_near",
  "failed",
  "finished",
  "new_best",
  "stuck",
  "shared",
  "approval_needed",
  "question",
  "answer_ready",
  "product_news",
];

/** Only the server sends these, for its own chats. */
const CHAT_EVENTS: ReadonlySet<NotificationEventType> = new Set([
  "approval_needed",
  "question",
  "answer_ready",
]);

/** The server's stop causes for a sandbox that its network traffic stopped. */
const TRAFFIC_CAUSES: ReadonlySet<string> = new Set([
  "sandbox_traffic",
  "sandbox_traffic_unmeasured",
]);

export const CHANNELS: readonly NotificationChannel[] = [
  "inbox",
  "email",
  "chrome",
  "slack",
  "ios",
];

/** A grid column: the hosted channels, plus macOS in the Mac app. */
export type GridChannel = NotificationChannel | "macos";

/** The Mac app's columns: every hosted channel stays, macOS is added. */
export const LOCAL_CHANNELS: readonly GridChannel[] = [...CHANNELS, "macos"];

export const HELD_CHANNELS: readonly NotificationHeldChannel[] = ["email", "chrome", "slack", "ios"];

/** The channels the hold can apply to: every delivery channel, so macOS too in the Mac app. */
export function heldChannels(local: LocalNotificationChannels | null): readonly GridChannel[] {
  return local ? [...HELD_CHANNELS, "macos"] : HELD_CHANNELS;
}

/** Whether a channel waits the hold. The macOS hold lives on the Mac app's own route. */
export function channelHeld(
  channel: GridChannel,
  held: readonly NotificationHeldChannel[],
  local: LocalNotificationChannels | null,
): boolean {
  if (channel === "macos") return local?.macos_held ?? false;
  return channel !== "inbox" && held.includes(channel);
}

/*
 * Channels every server delivers on. Slack is live only where the server has
 * a Slack app set up, and the iPhone where it has an Apple push key; elsewhere
 * the column stays visible and disabled.
 */
const LIVE_CHANNELS: ReadonlySet<GridChannel> = new Set(["inbox", "email", "chrome"]);

/** Whether a channel's column is usable on this server. */
export function channelLive(
  channel: GridChannel,
  slackConfigured: boolean,
  iosReady = false,
): boolean {
  if (channel === "ios") return iosReady;
  return channel === "slack" ? slackConfigured : LIVE_CHANNELS.has(channel);
}

/**
 * Only native macOS delivery depends on local configuration. Account channels
 * use hosted settings, even when the Mac has no local provider credentials.
 */
export function localOffReason(
  channel: GridChannel,
  local: LocalNotificationChannels | null,
): MessageKey | null {
  if (!local || channel !== "macos") return null;
  return local.channels[channel] === false ? "notifications.local.not_configured" : null;
}

/**
 * Preserve hosted preferences. Only unavailable native or iPhone delivery shows
 * off: their cells are on by default, so a lit one would promise a notification.
 */
export function cellShownOn(
  stored: boolean,
  channel: GridChannel,
  local: LocalNotificationChannels | null,
  iosReady = false,
): boolean {
  if (channel === "ios" && !iosReady) return false;
  return stored && localOffReason(channel, local) === null;
}

/**
 * Whether the grid's Slack cells take effect. Only the web account holds the
 * Slack install, so a grid on the Mac's own side (Local picked, or no link)
 * never posts to Slack.
 */
export function slackGridReady(slackConfigured: boolean, localGrid: boolean): boolean {
  return slackConfigured && !localGrid;
}

/** Whether the grid's iPhone cells take effect. The phone signs in to the web account only, so the rule is Slack's. */
export function iosGridReady(iosConfigured: boolean, localGrid: boolean): boolean {
  return iosConfigured && !localGrid;
}

/**
 * Use hosted Slack and iPhone availability and local native delivery availability.
 */
export function channelHeaderTip(
  channel: GridChannel,
  slackReady: boolean,
  local: LocalNotificationChannels | null,
  localGrid = false,
  iosReady = false,
): MessageKey[] {
  if (channel === "slack" && localGrid) return ["notifications.slack.local_grid"];
  if (channel === "ios" && !iosReady) {
    return [localGrid ? "notifications.ios.local_grid" : "notifications.ios.unavailable"];
  }
  if (channel !== "macos") {
    return channelLive(channel, slackReady, iosReady)
      ? [CHANNEL_KEYS[channel]]
      : ["notifications.slack.unavailable"];
  }
  const off = localOffReason(channel, local);
  return off ? [CHANNEL_KEYS[channel], off] : [CHANNEL_KEYS[channel]];
}

/**
 * Whether the page may be the Mac app. Local mode binds only to loopback, so
 * a hosted page never probes the local-only routes.
 */
export function maybeLocalHost(hostname: string): boolean {
  return hostname === "127.0.0.1" || hostname === "localhost" || hostname === "[::1]";
}

/** Whether a grid cell exists at all: product news only ever lands in the inbox, and no chat reaches macOS. */
export function cellExists(event: NotificationEventType, channel: GridChannel): boolean {
  if (event === "product_news") return channel === "inbox";
  return channel !== "macos" || !CHAT_EVENTS.has(event);
}

/** Whether the user may flip a grid cell now. */
export function cellEditable(
  event: NotificationEventType,
  channel: GridChannel,
  slackConfigured = false,
  local: LocalNotificationChannels | null = null,
  iosReady = false,
): boolean {
  // News is always in the inbox: the backend adds every entry for every user.
  if (event === "product_news") return false;
  if (!cellExists(event, channel)) return false;
  if (channel === "macos") return local !== null && localOffReason(channel, local) === null;
  return channelLive(channel, slackConfigured, iosReady);
}

export const EVENT_KEYS: Record<GridEventType, { label: MessageKey; tip: MessageKey }> = {
  budget_near: {
    label: "notifications.event.budget_near",
    tip: "notifications.event.budget_near_tip",
  },
  failed: { label: "notifications.event.failed", tip: "notifications.event.failed_tip" },
  finished: { label: "notifications.event.finished", tip: "notifications.event.finished_tip" },
  new_best: { label: "notifications.event.new_best", tip: "notifications.event.new_best_tip" },
  stuck: { label: "notifications.event.stuck", tip: "notifications.event.stuck_tip" },
  shared: { label: "notifications.event.shared", tip: "notifications.event.shared_tip" },
  approval_needed: {
    label: "notifications.event.approval_needed",
    tip: "notifications.event.approval_needed_tip",
  },
  question: { label: "notifications.event.question", tip: "notifications.event.question_tip" },
  answer_ready: {
    label: "notifications.event.answer_ready",
    tip: "notifications.event.answer_ready_tip",
  },
  product_news: {
    label: "notifications.event.product_news",
    tip: "notifications.event.product_news_tip",
  },
};

export const CHANNEL_KEYS: Record<GridChannel, MessageKey> = {
  inbox: "notifications.channel.inbox",
  email: "notifications.channel.email",
  chrome: "notifications.channel.chrome",
  slack: "notifications.channel.slack",
  ios: "notifications.channel.ios",
  macos: "notifications.channel.macos",
};

/** How the item's numbers are rendered; injected so this module stays pure. */
export interface FactFormatters {
  score: (n: number) => string;
  /** A signed score change. */
  delta: (n: number) => string;
  usd: (dollars: number) => string;
  /** Seconds to a compact duration. */
  duration: (seconds: number) => string;
}

/** A catalog key with its numbers, or (for news) the headline as written. */
export type ItemLine = { key: MessageKey; params: Record<string, string> } | { text: string };

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/**
 * The item's one-line title: the event with its key number, in the
 * wording of the catalog key it picks. A fact the event did not record
 * falls back to the plain wording rather than a dash.
 */
export function itemLine(item: NotificationItem, fmt: FactFormatters): ItemLine {
  const { facts } = item;
  const score = num(facts.score);
  const delta = num(facts.delta);
  const spent = num(facts.spent);
  const limit = num(facts.limit);
  const duration = num(facts.duration);
  switch (item.event_type) {
    case "finished":
    case "new_best": {
      const base = item.event_type === "finished" ? "finished" : "new_best";
      if (base === "finished" && TRAFFIC_CAUSES.has(facts.stop_cause ?? "")) {
        return { key: "notifications.item.finished_traffic", params: {} };
      }
      if (base === "finished" && facts.no_score === true) {
        return { key: "notifications.item.finished_no_score", params: {} };
      }
      if (score === null) {
        return { key: `notifications.item.${base}_plain` as MessageKey, params: {} };
      }
      if (delta === null) {
        return { key: `notifications.item.${base}` as MessageKey, params: { score: fmt.score(score) } };
      }
      return {
        key: `notifications.item.${base}_delta` as MessageKey,
        params: { score: fmt.score(score), delta: fmt.delta(delta) },
      };
    }
    case "failed":
      return duration === null
        ? { key: "notifications.item.failed_plain", params: {} }
        : { key: "notifications.item.failed", params: { duration: fmt.duration(duration) } };
    case "stuck":
      return score === null
        ? { key: "notifications.item.stuck_plain", params: {} }
        : { key: "notifications.item.stuck", params: { score: fmt.score(score) } };
    case "budget_near":
      return spent === null || limit === null
        ? { key: "notifications.item.budget_near_plain", params: {} }
        : {
            key: "notifications.item.budget_near",
            params: { spent: fmt.usd(spent), limit: fmt.usd(limit) },
          };
    case "shared": {
      const actor = typeof facts.actor === "string" && facts.actor ? facts.actor : null;
      if (!actor) return { key: "notifications.item.shared_plain", params: {} };
      const which = facts.kind === "role" || facts.kind === "transfer" ? facts.kind : "invite";
      return { key: `notifications.item.shared_${which}` as MessageKey, params: { actor } };
    }
    case "approval_needed":
    case "question":
    case "answer_ready":
      return { key: `notifications.item.${item.event_type}`, params: {} };
    case "product_news":
      return { text: item.title };
    case "phone_paired":
      return { key: "notifications.item.phone_paired", params: { phone: facts.phone ?? "" } };
    default:
      // A type from a server that is newer than this app.
      return { key: "notifications.bell.label", params: {} };
  }
}

/** Append an older page, dropping anything already shown (a poll may have shifted the list). */
export function appendPage(
  current: readonly NotificationItem[],
  older: readonly NotificationItem[],
): NotificationItem[] {
  const seen = new Set(current.map((item) => item.id));
  return [...current, ...older.filter((item) => !seen.has(item.id))];
}

/**
 * Fold a fresh first page into the list: the new head replaces the old one
 * and any older items already loaded by scrolling stay below it.
 */
export function mergeHead(
  current: readonly NotificationItem[],
  head: readonly NotificationItem[],
): NotificationItem[] {
  if (head.length === 0) return [];
  const oldest = head[head.length - 1]!.created_at;
  const headIds = new Set(head.map((item) => item.id));
  const tail = current.filter((item) => !headIds.has(item.id) && item.created_at < oldest);
  return [...head, ...tail];
}
