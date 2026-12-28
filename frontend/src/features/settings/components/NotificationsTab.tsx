"use client";

import * as React from "react";
import { useSession } from "next-auth/react";
import { useLayoutHint, useRememberedCount } from "@/shared/lib/layout-hint";
import { toast } from "react-toastify";

import {
  CHANNEL_ICONS,
  CHANNEL_KEYS,
  CHANNELS,
  EVENT_ICONS,
  EVENT_KEYS,
  EVENT_TYPES,
  type GridEventType,
  HELD_CHANNELS,
  LOCAL_CHANNELS,
  cellEditable,
  cellExists,
  cellShownOn,
  channelHeaderTip,
  channelHeld,
  channelLive,
  chromeCellAction,
  currentPushSubscription,
  heldChannels,
  iosGridReady,
  localOffReason,
  pushPermission,
  requestNativePermission,
  slackCellAction,
  slackConfigured,
  slackGridReady,
  slackReturnParam,
  subscribePush,
  toastPushResult,
  useLocalNotificationChannels,
  type GridChannel,
} from "@/features/notifications";
import {
  getNotificationPreferences,
  getSlackConnection,
  startSlackOAuth,
  updateLocalMacosCells,
  updateLocalMacosHeld,
  updateNotificationPreferences,
  webPicked,
  type LocalNotificationChannels,
  type SlackConnection,
  type NotificationChannel,
  type NotificationPreferences,
  type NotificationPreferencesPatch,
} from "@/shared/lib/api";
import {
  forgetResource,
  prefetchResource,
  useCachedResource,
} from "@/shared/hooks/use-cached-resource";
import { onLinkChange } from "@/shared/hooks/use-linked-account";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { RESOURCE_MODE_EVENT } from "@/shared/lib/resource-mode";
import { hostedAppUrl } from "@/shared/lib/share-link";
import { setDevicePrefs, useDevicePrefs, type DevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import {
  Bell,
  BellSlash,
  CaretDown,
  ChatText,
  Check,
  Clock,
  EyeSlash,
  ListChecks,
  SpeakerHigh,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { InlineWarningRow } from "@/shared/ui/inline-warning-row";
import { NumberInput } from "@/shared/ui/number-input";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import {
  SETTINGS_ICON_CLASS,
  SETTINGS_SELECT_CLASS,
  SETTINGS_TITLE_CLASS,
  SettingsRow,
} from "@/shared/ui/settings-row";
import { Ghost } from "@/shared/ui/skeleton";
import { TooltipBody, TooltipButton } from "@/shared/ui/tooltip-button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { selectTriggerClass } from "@/shared/ui/primitives/select";
import { Switch } from "@/shared/ui/primitives/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/shared/ui/primitives/table";

import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { LoadingArea } from "@/shared/ui/loading-area";
import { PrefSelect, PrefSwitch } from "./PrefRows";
import { SlackConnectionSection, SlackConnectionSkeleton } from "./SlackConnectionSection";

const MIN_HOLD = 0;
const MAX_HOLD = 1440;
// Typing "15" passes through "1"; only the settled value is saved.
const HOLD_SAVE_DELAY_MS = 600;

// Product news always shows in the inbox and nowhere else, so its row has nothing to set.
const GRID_EVENTS = EVENT_TYPES.filter((event) => event !== "product_news");

/** The grid shares the start and end lines of the rows below it. Its scroll box is 12px wider on each side: the
    focus rings and the switches' invisible hit areas need the room, or the box would clip and scroll. */
const GRID_FRAME = "hidden sm:block [&>[data-slot=table-container]]:-mx-3 [&>[data-slot=table-container]]:w-auto [&>[data-slot=table-container]]:px-3";
/** The last channel has no end padding, so its column is that much narrower and the switches keep one pitch. */
const GRID_LAST_HEAD = "last:w-[3.125rem] last:pe-0";
const GRID_LAST_CELL = "last:overflow-visible last:pe-0";
/** As wide as a switch, so an icon and its switches share one center line in the last column too. */
const GRID_MARK = "mx-auto flex w-9 justify-center [:last-child>&]:me-0";

/** A header is not focusable on its own, so its tooltip hangs on a focusable wrapper. */
function Tip({
  title,
  detail,
  atStart = false,
  children,
}: {
  title: string;
  detail?: string;
  atStart?: boolean;
  children: React.ReactElement;
}) {
  return (
    <TooltipButton
      tooltip={<TooltipBody title={title} detail={detail} centered={!atStart} />}
      side="top"
      align={atStart ? "start" : "center"}
    >
      <span
        tabIndex={0}
        className="inline-flex rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45"
      >
        {children}
      </span>
    </TooltipButton>
  );
}

function EventHeader({ event }: { event: GridEventType }) {
  const EventIcon = EVENT_ICONS[event];
  const keys = EVENT_KEYS[event];
  return (
    // Opens from the label's start edge, so a long detail never spills over the Settings rail.
    <Tip title={msg(keys.label)} detail={msg(keys.tip)} atStart>
      <span className={cn("inline-flex min-w-0 items-center gap-3", SETTINGS_TITLE_CLASS)}>
        <EventIcon className={SETTINGS_ICON_CLASS} aria-hidden="true" />
        <span className="min-w-0 text-pretty break-words">{msg(keys.label)}</span>
      </span>
    </Tip>
  );
}

function ChannelHeader({
  channel,
  slackReady,
  iosReady,
  local,
  localGrid,
}: {
  channel: GridChannel;
  slackReady: boolean;
  iosReady: boolean;
  local: LocalNotificationChannels | null;
  localGrid: boolean;
}) {
  const ChannelIcon = CHANNEL_ICONS[channel];
  const live =
    channel === "macos"
      ? localOffReason(channel, local) === null
      : channelLive(channel, slackReady, iosReady);
  const detail = channelHeaderTip(channel, slackReady, local, localGrid, iosReady)
    .filter((key) => key !== CHANNEL_KEYS[channel])
    .map((key) => msg(key))
    .join(" ");
  return (
    <Tip title={msg(CHANNEL_KEYS[channel])} detail={detail || undefined}>
      <ChannelIcon
        className={cn("size-4", live ? "text-muted-foreground" : "text-muted-foreground/45")}
        aria-label={msg(CHANNEL_KEYS[channel])}
      />
    </Tip>
  );
}

interface CellProps {
  event: GridEventType;
  channel: GridChannel;
  checked: boolean;
  disabled: boolean;
  slackReady: boolean;
  iosReady: boolean;
  local: LocalNotificationChannels | null;
  onChange: (on: boolean) => void;
}

/** One grid cell as a switch: the desktop table. */
function SwitchCell({
  event,
  channel,
  checked,
  disabled,
  slackReady,
  iosReady,
  local,
  onChange,
}: CellProps) {
  if (!cellExists(event, channel)) return null;
  const locked = !cellEditable(event, channel, slackReady, local, iosReady);
  const label = `${msg(EVENT_KEYS[event].label)}: ${msg(CHANNEL_KEYS[channel])}`;
  return (
    <Switch
      checked={checked}
      disabled={disabled || locked}
      onCheckedChange={onChange}
      aria-label={label}
    />
  );
}

/** One grid cell as an icon toggle: the phone row. */
function IconCell({
  event,
  channel,
  checked,
  disabled,
  slackReady,
  iosReady,
  local,
  onChange,
}: CellProps) {
  const ChannelIcon = CHANNEL_ICONS[channel];
  if (!cellExists(event, channel)) return <span className="size-11" aria-hidden="true" />;
  const locked = !cellEditable(event, channel, slackReady, local, iosReady);
  const label = `${msg(EVENT_KEYS[event].label)}: ${msg(CHANNEL_KEYS[channel])}`;
  return (
    <TooltipButton tooltip={label}>
      <button
        type="button"
        aria-pressed={checked}
        aria-label={label}
        disabled={disabled || locked}
        onClick={() => onChange(!checked)}
        className={cn(
          "group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 flex size-11 items-center justify-center rounded-lg border transition-colors duration-150 ease-out cursor-pointer motion-reduce:transition-none",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45",
          "disabled:cursor-not-allowed disabled:opacity-45",
          checked
            ? "on-primary"
            : "border-border/60 text-muted-foreground hover:bg-accent hover:text-foreground",
        )}
      >
        <ChannelIcon className="size-4" weight={checked ? "fill" : "bold"} aria-hidden="true" />
      </button>
    </TooltipButton>
  );
}

/** The bone of an event's row header: its icon and its label, at their real size. */
function EventBone({ event }: { event: GridEventType }) {
  const EventIcon = EVENT_ICONS[event];
  return (
    <span className="inline-flex min-w-0 items-center gap-3 text-sm font-medium">
      <Ghost>
        <EventIcon className="size-4 shrink-0 rounded" aria-hidden="true" />
      </Ghost>
      <Ghost>
        <span className="min-w-0 rounded text-pretty break-words">
          {msg(EVENT_KEYS[event].label)}
        </span>
      </Ghost>
    </span>
  );
}

/**
 * The grid while the preferences load: the same table and phone rows as the
 * grid, with a bone in place of each header icon, label and toggle.
 */
function GridSkeleton({ columns }: { columns: readonly GridChannel[] }) {
  return (
    // aria-hidden: the bones keep each event label's real text to size them,
    // and a screen reader must not read that text as a table with no toggles.
    <div aria-busy="true">
      <div aria-hidden="true">
        <div className={GRID_FRAME}>
          <Table>
            <TableHeader className="static bg-transparent backdrop-blur-none">
              <TableRow>
                <TableHead className="h-10 ps-0" />
                {columns.map((channel) => {
                  const ChannelIcon = CHANNEL_ICONS[channel];
                  return (
                    <TableHead key={channel} className={cn("h-10 w-16", GRID_LAST_HEAD)}>
                      <div className={GRID_MARK}>
                        <Ghost>
                          <ChannelIcon className="size-4 rounded" aria-hidden="true" />
                        </Ghost>
                      </div>
                    </TableHead>
                  );
                })}
              </TableRow>
            </TableHeader>
            <TableBody>
              {GRID_EVENTS.map((event) => (
                <TableRow key={event}>
                  <TableHead scope="row" className="h-auto py-2.5 ps-0 font-normal whitespace-normal">
                    <EventBone event={event} />
                  </TableHead>
                  {columns.map((channel) => (
                    <TableCell key={channel} className={GRID_LAST_CELL}>
                      <div className={GRID_MARK}>
                        {cellExists(event, channel) && (
                          <Ghost>
                            <span className="inline-flex h-5 w-9 rounded-full" />
                          </Ghost>
                        )}
                      </div>
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>

        <ul className="flex flex-col sm:hidden">
          {GRID_EVENTS.map((event) => (
            <li
              key={event}
              className="flex flex-col gap-2 border-b border-border/30 py-2.5 last:border-b-0"
            >
              <EventBone event={event} />
              <div className="flex gap-2">
                {columns.map((channel) =>
                  cellExists(event, channel) ? (
                    <Ghost key={channel}>
                      <span className="size-11 rounded-lg any-pointer-coarse:size-[44px]" />
                    </Ghost>
                  ) : (
                    <span key={channel} className="size-11" />
                  ),
                )}
              </div>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}

interface NotificationsRead {
  prefs: NotificationPreferences;
  slack: SlackConnection | null;
}

const NOTIFICATIONS_KEY = "settings:notifications";
// 0: this server has no Slack, 1: not connected, 2: connected.
const SLACK_LAYOUT_KEY = "settings-slack";
// A signed-out tab reads nothing, under its own key.
const SIGNED_OUT_KEY = "settings:notifications:signed-out";

/** Read the notification preferences and the Slack connection; a failed Slack read shows none. */
const readNotifications = timedRead(NOTIFICATIONS_KEY, async (): Promise<NotificationsRead> => {
  const [prefs, slack] = await Promise.all([
    getNotificationPreferences(),
    getSlackConnection().catch(() => null),
  ]);
  return { prefs, slack };
});

const readNothing = () => Promise.resolve(null);

/** Start the notification settings read before the tab opens, so the tab shows them at once. */
export function prefetchNotifications(): void {
  void prefetchResource(NOTIFICATIONS_KEY, readNotifications).catch(() => undefined);
}

/**
 * Notification routing: a grid of update kinds by the places they reach the
 * user, the Slack connection, and how long non-urgent updates wait and on
 * which channels. Every change saves at once.
 */
export function NotificationsTab() {
  const { notifyChat, notifySound } = useDevicePrefs();
  const { data: session } = useSession();
  const signedOut = !session?.user;
  const key = signedOut ? SIGNED_OUT_KEY : NOTIFICATIONS_KEY;
  const {
    data: read,
    failed: loadError,
    loading,
    reload: load,
    set: setRead,
    stale,
  } = useCachedResource<NotificationsRead | null>(key, signedOut ? readNothing : readNotifications);
  const [prefs, setPrefs] = React.useState<NotificationPreferences | null>(read?.prefs ?? null);
  const wait = useFirstLoadWait(key, !signedOut && prefs === null && !loadError, loadError);
  const [hold, setHold] = React.useState<number | "">(read?.prefs.hold_minutes ?? "");
  const holdTimer = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  // Whether this browser holds a push subscription; Chrome cells need one to deliver here.
  const [pushSubscribed, setPushSubscribed] = React.useState(false);
  const [chromeBlocked, setChromeBlocked] = React.useState(false);
  const [subscribing, setSubscribing] = React.useState(false);
  // While the grid waits for a new read, the kept answer can be another account's.
  const slack = prefs ? (read?.slack ?? null) : null;
  // Only some servers offer Slack, so its row keeps a place when the last answer had it.
  useRememberedCount(
    SLACK_LAYOUT_KEY,
    slack ? (slack.configured ? (slack.connected ? 2 : 1) : 0) : null,
  );
  const slackLayout = useLayoutHint<number>(SLACK_LAYOUT_KEY) ?? 0;
  const [slackConnecting, setSlackConnecting] = React.useState(false);
  // Native macOS delivery stays local; account channels use the hosted service.
  const [local, setLocal] = useLocalNotificationChannels(!signedOut);

  React.useEffect(() => {
    let alive = true;
    setChromeBlocked(pushPermission() === "denied");
    void currentPushSubscription()
      .then((subscription) => {
        if (alive) setPushSubscribed(subscription !== null);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);

  // A reload after a link or mode change bumps this, so a save that started before it shows nothing stale.
  const loadVersion = React.useRef(0);
  // The newest picks, so a fast second pick builds on the first before the next render.
  const latest = React.useRef(prefs);
  // The server's last answer, which a failed save goes back to.
  const confirmed = React.useRef(read ?? null);
  // Saves go out one by one, so the server ends with the newest pick.
  const saving = React.useRef(0);
  const saveQueue = React.useRef<Promise<void>>(Promise.resolve());

  const show = React.useCallback((next: NotificationPreferences | null) => {
    latest.current = next;
    setPrefs(next);
  }, []);
  const showConfirmed = React.useCallback(() => {
    // An answer that comes while a newer pick still saves is older than that pick.
    if (!confirmed.current || saving.current > 0) return;
    show(confirmed.current.prefs);
    if (!holdTimer.current) setHold(confirmed.current.prefs.hold_minutes);
  }, [show]);

  React.useEffect(() => {
    if (!read) return;
    confirmed.current = read;
    showConfirmed();
  }, [read, showConfirmed]);

  React.useEffect(() => {
    // A link or mode change makes the kept answer wrong, so the grid waits for the new read.
    const refresh = () => {
      ++loadVersion.current;
      forgetResource(key);
      saving.current = 0;
      confirmed.current = null;
      show(null);
      if (holdTimer.current) clearTimeout(holdTimer.current);
      holdTimer.current = null;
      load();
    };
    const unsubscribe = onLinkChange(refresh);
    window.addEventListener(RESOURCE_MODE_EVENT, refresh);
    const onFocus = () => {
      // No change here, so a failed read keeps the grid and shows no error.
      if (isLocalMode() && !signedOut)
        void prefetchResource(key, readNotifications).catch(() => undefined);
    };
    window.addEventListener("focus", onFocus);
    return () => {
      unsubscribe();
      window.removeEventListener(RESOURCE_MODE_EVENT, refresh);
      window.removeEventListener("focus", onFocus);
    };
  }, [key, load, show, signedOut]);

  // The Slack OAuth callback lands back here with ?slack=connected|error; say so once.
  React.useEffect(() => {
    const result = slackReturnParam(window.location.search);
    if (!result) return;
    if (result === "connected") toast.success(msg("notifications.slack.connected"));
    else toast.error(msg("notifications.slack.connect_error"));
    const url = new URL(window.location.href);
    url.searchParams.delete("slack");
    window.history.replaceState(
      window.history.state,
      "",
      `${url.pathname}${url.search}${url.hash}`,
    );
  }, []);

  const connectSlack = React.useCallback(async () => {
    if (isLocalMode()) {
      const url = hostedAppUrl("/?settings=notifications");
      if (url) window.open(url, "_blank", "noopener,noreferrer");
      return;
    }
    setSlackConnecting(true);
    try {
      const { authorize_url } = await startSlackOAuth();
      window.location.assign(authorize_url);
    } catch (err) {
      setSlackConnecting(false);
      toast.error(userErrorMessage(err, msg("notifications.slack.connect_error")));
    }
  }, []);

  React.useEffect(
    () => () => {
      if (holdTimer.current) clearTimeout(holdTimer.current);
    },
    [],
  );

  // The change shows at once; a failed save puts back what the server holds.
  const save = React.useCallback(
    (patch: NotificationPreferencesPatch, optimistic: NotificationPreferences) => {
      const version = loadVersion.current;
      show(optimistic);
      saving.current += 1;
      saveQueue.current = saveQueue.current.then(async () => {
        // The account changed while this pick waited, so it is not for the account now shown.
        if (stale() || version !== loadVersion.current) return;
        const saved = await updateNotificationPreferences(patch).catch(() => null);
        if (stale()) return;
        if (version !== loadVersion.current) {
          load();
          return;
        }
        saving.current -= 1;
        if (!saved) {
          showConfirmed();
          toast.error(msg("settings.notifications.prefs_save_error"));
          return;
        }
        // The answer is the new kept value, so the tab does not read again.
        confirmed.current = { prefs: saved, slack: confirmed.current?.slack ?? null };
        setRead(confirmed.current);
        toast.success(msg("settings.notifications.prefs_saved"));
      });
    },
    [load, setRead, show, showConfirmed, stale],
  );

  const slackChanged = (next: SlackConnection) => {
    // Another read or link replaced the connection that this change started from, so ask the server.
    if (!confirmed.current || confirmed.current.slack !== slack) return load();
    setRead({ ...confirmed.current, slack: next });
  };

  // The macOS column lives on its own local route; same optimistic save as the grid.
  const writeMacosCell = async (event: GridEventType, on: boolean) => {
    if (!local) return;
    const before = local;
    setLocal({ ...local, macos: { ...local.macos, [event]: on } });
    try {
      setLocal(await updateLocalMacosCells({ [event]: on }));
      toast.success(msg("settings.notifications.prefs_saved"));
    } catch {
      setLocal(before);
      toast.error(msg("settings.notifications.prefs_save_error"));
    }
  };

  // Turning macOS on asks for permission first; this click is the user gesture it needs.
  const turnOnMacos = async () => (await requestNativePermission()) === "granted";

  const writeCell = (event: GridEventType, channel: NotificationChannel, on: boolean) => {
    const now = latest.current;
    if (!now) return;
    const grid = { ...now.grid, [event]: { ...now.grid[event], [channel]: on } };
    save({ grid: { [event]: { [channel]: on } } }, { ...now, grid });
  };

  // Turning a Chrome cell on in a browser that can't receive pushes yet asks for
  // permission first (this click is the user gesture Chrome requires).
  const setCell = async (event: GridEventType, channel: GridChannel, on: boolean) => {
    if (channel === "macos") {
      if (on && !(await turnOnMacos())) return;
      return void writeMacosCell(event, on);
    }
    // The cell is saved before leaving for Slack, so it is on once the install returns.
    if (channel === "slack" && slackCellAction(slack, on) === "connect") {
      writeCell(event, channel, on);
      return void connectSlack();
    }
    if (channel !== "chrome" || !on || isLocalMode()) return writeCell(event, channel, on);
    const action = chromeCellAction(pushPermission(), pushSubscribed);
    if (action === "blocked") return setChromeBlocked(true);
    if (action === "unsupported") return toastPushResult("unsupported");
    if (action === "subscribe") {
      setSubscribing(true);
      const result = await subscribePush();
      setSubscribing(false);
      if (result === "denied") return setChromeBlocked(true);
      if (result !== "subscribed") return toastPushResult(result);
      setPushSubscribed(true);
    }
    writeCell(event, channel, on);
  };

  const setHoldMinutes = (minutes: number) => {
    setHold(minutes);
    if (holdTimer.current) clearTimeout(holdTimer.current);
    holdTimer.current = setTimeout(() => {
      holdTimer.current = null;
      const now = latest.current;
      if (!now || minutes === now.hold_minutes) return;
      save({ hold_minutes: minutes }, { ...now, hold_minutes: minutes });
    }, HOLD_SAVE_DELAY_MS);
  };

  // The macOS hold lives on the Mac app's own route; same optimistic save as the grid.
  const toggleMacosHeld = async () => {
    if (!local) return;
    const before = local;
    setLocal({ ...local, macos_held: !local.macos_held });
    try {
      setLocal(await updateLocalMacosHeld(!before.macos_held));
      toast.success(msg("settings.notifications.prefs_saved"));
    } catch {
      setLocal(before);
      toast.error(msg("settings.notifications.prefs_save_error"));
    }
  };

  const toggleHeld = (channel: GridChannel) => {
    if (channel === "macos") return void toggleMacosHeld();
    const now = latest.current;
    if (!now || channel === "inbox") return;
    const held = now.held_channels.includes(channel)
      ? now.held_channels.filter((c) => c !== channel)
      : HELD_CHANNELS.filter((c) => c === channel || now.held_channels.includes(c));
    save({ held_channels: held }, { ...now, held_channels: held });
  };

  const disabled = signedOut || prefs === null;
  // The grid follows the Local/Web pick; only the web account's grid can reach Slack and the iPhone.
  const localGrid = isLocalMode() && !webPicked();
  const slackReady = slackGridReady(slackConfigured(slack), localGrid);
  const iosReady = iosGridReady(prefs?.ios_configured ?? false, localGrid);
  const columns = local ? LOCAL_CHANNELS : CHANNELS;
  const cellProps = (event: GridEventType, channel: GridChannel): CellProps => ({
    event,
    channel,
    checked: cellShownOn(
      channel === "macos"
        ? (local?.macos[event] ?? false)
        : (prefs?.grid[event]?.[channel] ?? false),
      channel,
      local,
      iosReady,
    ),
    disabled:
      disabled || (channel === "chrome" && subscribing) || (channel === "slack" && slackConnecting),
    slackReady,
    iosReady,
    local,
    onChange: (on) => void setCell(event, channel, on),
  });

  const holdable = heldChannels(local);
  const heldNow = prefs ? holdable.filter((c) => channelHeld(c, prefs.held_channels, local)) : [];

  return (
    <div className="space-y-4">
      {loadError && (
        <InlineErrorRow
          message={msg("settings.notifications.prefs_load_error")}
          className="items-center py-2"
          action={
            <RetryIconButton
              label={msg("settings.notifications.retry")}
              onClick={load}
              loading={loading}
            />
          }
        />
      )}

      <section data-setup="notification-grid" className="space-y-2">
        {prefs === null && !loadError ? (
          <LoadingArea wait={wait}>
            <GridSkeleton columns={columns} />
          </LoadingArea>
        ) : (
          <>
            <div className={GRID_FRAME}>
              <Table>
                {/* The shared sticky, tinted header is for long scrolling tables; this
                    short grid sits on the Settings card, so only a hairline divides it. */}
                <TableHeader className="static bg-transparent backdrop-blur-none">
                  <TableRow>
                    <TableHead className="h-10 ps-0">
                      <span className="sr-only">{msg("settings.notifications.grid.label")}</span>
                    </TableHead>
                    {columns.map((channel) => (
                      <TableHead key={channel} className={cn("h-10 w-16", GRID_LAST_HEAD)}>
                        <div className={GRID_MARK}>
                          <ChannelHeader
                            channel={channel}
                            slackReady={slackReady}
                            iosReady={iosReady}
                            local={local}
                            localGrid={localGrid}
                          />
                        </div>
                      </TableHead>
                    ))}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {GRID_EVENTS.map((event) => (
                    <TableRow key={event}>
                      <TableHead
                        scope="row"
                        className="h-auto py-2.5 ps-0 font-normal whitespace-normal text-foreground"
                      >
                        <EventHeader event={event} />
                      </TableHead>
                      {columns.map((channel) => (
                        <TableCell key={channel} className={GRID_LAST_CELL}>
                          <div className={GRID_MARK}>
                            <SwitchCell {...cellProps(event, channel)} />
                          </div>
                        </TableCell>
                      ))}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>

            <ul className="flex flex-col sm:hidden">
              {GRID_EVENTS.map((event) => (
                <li
                  key={event}
                  className="flex flex-col gap-2 border-b border-border/30 py-2.5 last:border-b-0"
                >
                  <EventHeader event={event} />
                  <div className="flex gap-2">
                    {columns.map((channel) => (
                      <IconCell key={channel} {...cellProps(event, channel)} />
                    ))}
                  </div>
                </li>
              ))}
            </ul>
          </>
        )}

        {chromeBlocked && (
          <InlineWarningRow
            // One row: a narrow dialog cuts the text, and the tooltip keeps all of it.
            message={
              <span className="block truncate" title={msg("notifications.push.blocked")}>
                {msg("notifications.push.blocked")}
              </span>
            }
            className="items-center"
            onDismiss={() => setChromeBlocked(false)}
          />
        )}
      </section>

      {prefs === null && !loadError && !signedOut && slackLayout > 0 && (
        <section className="border-t border-border/40 pt-2">
          <SlackConnectionSkeleton connected={slackLayout === 2} />
        </section>
      )}
      {slack?.configured && (
        <section className="border-t border-border/40 pt-2">
          <SlackConnectionSection
            connection={slack}
            onConnect={() => void connectSlack()}
            connecting={slackConnecting}
            onChange={slackChanged}
          />
        </section>
      )}

      <section className="border-t border-border/40 pt-2">
        <SettingsRow
          icon={Clock}
          label={msg("settings.notifications.hold.label")}
          description={msg("settings.notifications.hold.description")}
        >
          <label htmlFor="notification-hold-minutes" className="sr-only">
            {msg("settings.notifications.hold.minutes")}
          </label>
          <span className="inline-flex items-center gap-1.5">
            <NumberInput
              id="notification-hold-minutes"
              value={hold}
              min={MIN_HOLD}
              max={MAX_HOLD}
              size="sm"
              className="w-28"
              disabled={disabled}
              onChange={setHoldMinutes}
            />
            <span aria-hidden="true" className="text-sm text-muted-foreground">
              {msg("settings.notifications.hold.unit")}
            </span>
          </span>
        </SettingsRow>
        <SettingsRow
          icon={ListChecks}
          label={msg("settings.notifications.hold.channels")}
          description={msg("settings.notifications.hold.channels_description")}
        >
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                disabled={disabled}
                aria-label={msg("settings.notifications.hold.channels")}
                className={cn(
                  selectTriggerClass,
                  SETTINGS_SELECT_CLASS,
                  // Many channels wrap to a second line, so the height is a minimum.
                  "min-h-[44px] py-1 text-start whitespace-normal sm:min-h-8 [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]",
                )}
              >
                <span className="flex min-w-0 flex-wrap items-center gap-x-2.5 gap-y-1">
                  {heldNow.length > 0
                    ? heldNow.map((channel) => {
                        const ChannelIcon = CHANNEL_ICONS[channel];
                        return (
                          <span key={channel} className="inline-flex items-center gap-1.5">
                            <ChannelIcon
                              className="size-4 shrink-0 text-muted-foreground"
                              aria-hidden="true"
                            />
                            {msg(CHANNEL_KEYS[channel])}
                          </span>
                        );
                      })
                    : msg("settings.notifications.hold.none")}
                </span>
                <CaretDown
                  className="size-4 opacity-50 transition-[rotate,opacity] duration-120 ease-[cubic-bezier(0.2,0.8,0.2,1)] group-hover/select-trigger:opacity-80 group-data-[state=open]/select-trigger:rotate-180 group-data-[state=open]/select-trigger:opacity-80"
                  aria-hidden="true"
                />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="min-w-44">
              {holdable.map((channel) => {
                const ChannelIcon = CHANNEL_ICONS[channel];
                const on = heldNow.includes(channel);
                // Local runs never reach Slack or the iPhone, so holding them here would do nothing.
                const webOnly = localGrid && (channel === "slack" || channel === "ios");
                return (
                  <DropdownMenuItem
                    key={channel}
                    role="menuitemcheckbox"
                    aria-checked={on}
                    disabled={webOnly}
                    // Picking several channels is the point; keep the menu open.
                    onSelect={(e) => {
                      e.preventDefault();
                      toggleHeld(channel);
                    }}
                  >
                    <ChannelIcon
                      className="size-4 shrink-0 text-muted-foreground"
                      aria-hidden="true"
                    />
                    <span className="flex min-w-0 flex-1 flex-col">
                      {msg(CHANNEL_KEYS[channel])}
                      {webOnly && (
                        <span className="max-w-56 text-pretty text-xs text-muted-foreground">
                          {msg(`notifications.${channel}.local_grid`)}
                        </span>
                      )}
                    </span>
                    <Check
                      className={cn("size-4 text-primary", on ? "opacity-100" : "opacity-0")}
                      aria-hidden="true"
                    />
                  </DropdownMenuItem>
                );
              })}
            </DropdownMenuContent>
          </DropdownMenu>
        </SettingsRow>
      </section>

      <section className="border-t border-border/40 pt-2">
        <PrefSelect<DevicePrefs["notifyChat"]>
          icon={ChatText}
          label={msg("settings.notifications.chat")}
          description={msg("settings.notifications.chat.description")}
          value={notifyChat}
          options={[
            { value: "away", label: msg("settings.notifications.chat.away"), icon: EyeSlash },
            { value: "always", label: msg("settings.notifications.chat.always"), icon: Bell },
            { value: "never", label: msg("settings.notifications.chat.never"), icon: BellSlash },
          ]}
          onChange={(next) => setDevicePrefs({ notifyChat: next })}
        />
        <PrefSwitch
          icon={SpeakerHigh}
          label={msg("settings.notifications.sound")}
          description={msg("settings.notifications.sound.description")}
          checked={notifySound}
          onChange={(next) => setDevicePrefs({ notifySound: next })}
        />
      </section>
    </div>
  );
}
