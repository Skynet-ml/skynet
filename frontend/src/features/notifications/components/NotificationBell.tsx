"use client";

import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useRouter } from "next/navigation";
import { useSession } from "next-auth/react";

import { useSettingsActions } from "@/features/settings";
import type { NotificationItem, NotificationTab } from "@/shared/lib/api";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { formatRelativeTime, formatScore } from "@/shared/lib/formatters";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { sessionIdentity } from "@/shared/lib/session-identity";
import { FOCUS_RING, FOCUS_RING_INSET } from "@/shared/lib/focus-ring";
import { moveByArrowKeys } from "@/shared/lib/radio-navigation";
import { cn } from "@/shared/lib/utils";
import { useIsPhone } from "@/shared/hooks/use-device-class";
import { useWait } from "@/shared/hooks/use-wait";
import { CountBadge } from "@/shared/ui/count-badge";
import { Bell, Checks, Gear, Trash, X, type FillableIcon, FunnelSimple, ListBullets } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Skeleton, TextBone } from "@/shared/ui/skeleton";
import { TooltipBody, TooltipButton } from "@/shared/ui/tooltip-button";
import { SlidingRow } from "@/shared/ui/sliding-row";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { Sheet, SheetContent, SheetTitle } from "@/shared/ui/primitives/sheet";
import { RowPresence, useRowMotion } from "@/shared/ui/list-motion";
import { WaitProgress } from "@/shared/ui/wait-progress";

import { useInbox, type Inbox } from "../hooks/use-inbox";
import { useNativeNotifications } from "../hooks/use-native-notifications";
import { itemLine, type FactFormatters } from "../lib/catalog";
import { EVENT_ICONS } from "./icons";

const ICON_BUTTON =
  "group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 relative inline-flex size-8 items-center justify-center rounded-lg text-muted-foreground transition-[background-color,color,scale] duration-150 ease-out motion-reduce:transition-none motion-safe:enabled:active:scale-95 cursor-pointer hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45 disabled:cursor-not-allowed disabled:opacity-40 any-pointer-coarse:size-11";

const RINGED_ICON_BUTTON = cn(ICON_BUTTON, FOCUS_RING);

const TABS: ReadonlyArray<{
  value: NotificationTab;
  icon: FillableIcon;
  label: "notifications.tab.focused" | "notifications.tab.everything";
  tip: "notifications.tab.focused_tip" | "notifications.tab.everything_tip";
}> = [
  {
    value: "focused",
    icon: FunnelSimple,
    label: "notifications.tab.focused",
    tip: "notifications.tab.focused_tip",
  },
  {
    value: "everything",
    icon: ListBullets,
    label: "notifications.tab.everything",
    tip: "notifications.tab.everything_tip",
  },
];

const EMPTY_TEXT = {
  focused: "notifications.empty.focused",
  everything: "notifications.empty.everything",
} as const satisfies Record<NotificationTab, string>;

function compactDuration(seconds: number): string {
  const locale = getActiveIntlLocale();
  const [value, unit] =
    seconds >= 3600
      ? [seconds / 3600, "hour"]
      : seconds >= 60
        ? [seconds / 60, "minute"]
        : [seconds, "second"];
  return new Intl.NumberFormat(locale, {
    style: "unit",
    unit,
    unitDisplay: "short",
    maximumFractionDigits: unit === "hour" ? 1 : 0,
  }).format(value);
}

const FORMATTERS: FactFormatters = {
  score: formatScore,
  delta: (n) => (n > 0 ? `+${formatScore(n)}` : formatScore(n)),
  usd: (dollars) =>
    new Intl.NumberFormat(getActiveIntlLocale(), {
      style: "currency",
      currency: "USD",
      maximumFractionDigits: 2,
    }).format(dollars),
  duration: compactDuration,
};

function ItemRow({
  item,
  onOpen,
  onRemove,
}: {
  item: NotificationItem;
  onOpen: (item: NotificationItem) => void;
  onRemove: (item: NotificationItem) => void;
}) {
  const reduceMotion = useReducedMotion();
  const rowRef = React.useRef<HTMLLIElement>(null);
  useRowMotion(rowRef);
  // A server that is newer than this app can send a type that it does not know.
  const EventIcon = EVENT_ICONS[item.event_type] ?? Bell;
  const line = itemLine(item, FORMATTERS);
  const unread = item.read_at === null;
  const isNews = item.event_type === "product_news";
  const secondary = isNews ? (item.facts.detail ?? "") : item.title;
  return (
    <motion.li
      ref={rowRef}
      layout={reduceMotion ? false : "position"}
      className={cn(
        "group flex items-start transition-colors",
        "hover:bg-accent/50 has-[:focus-visible]:bg-accent/60",
      )}
    >
      <button
        type="button"
        onClick={() => onOpen(item)}
        className={cn(FOCUS_RING_INSET, "flex min-w-0 flex-1 items-start gap-3 py-3 ps-4 pe-1 text-start cursor-pointer")}
      >
        <EventIcon
          className={cn(
            "mt-0.5 size-4 shrink-0",
            item.urgent ? "text-destructive" : "text-muted-foreground",
          )}
          aria-hidden="true"
        />
        <span className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span
            className={cn(
              "truncate text-sm",
              unread ? "font-medium text-foreground" : "text-foreground/80",
            )}
          >
            {"text" in line ? line.text : formatMsg(line.key, line.params)}
          </span>
          <span className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
            {secondary && <span className="truncate">{secondary}</span>}
            {secondary && <span aria-hidden="true">·</span>}
            <time dateTime={item.created_at} className="shrink-0">
              {formatRelativeTime(item.created_at)}
            </time>
          </span>
        </span>
        <span className="mt-1.5 flex size-2 shrink-0 items-center justify-center">
          {unread && (
            <span className="size-2 rounded-full bg-primary-fill">
              <span className="sr-only">{msg("notifications.unread")}</span>
            </span>
          )}
        </span>
      </button>
      <TooltipButton tooltip={msg("notifications.remove")}>
        <button
          type="button"
          aria-label={msg("notifications.remove")}
          onClick={() => onRemove(item)}
          className={cn(
            RINGED_ICON_BUTTON,
            "me-2 mt-2 size-7 shrink-0 opacity-0 any-pointer-coarse:size-10 any-pointer-coarse:mt-1",
            "group-hover:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100",
          )}
        >
          <X className="size-3.5" aria-hidden="true" />
        </button>
      </TooltipButton>
    </motion.li>
  );
}

/** Clears the open tab in one press. */
function ClearAllButton({
  tab,
  disabled,
  onClear,
}: {
  tab: NotificationTab;
  disabled: boolean;
  onClear: (event: React.MouseEvent<HTMLElement>) => void;
}) {
  const label = msg(
    tab === "focused" ? "notifications.clear.focused" : "notifications.clear.everything",
  );
  return (
    <TooltipButton tooltip={label}>
      <button
        type="button"
        aria-label={label}
        disabled={disabled}
        onClick={onClear}
        className={RINGED_ICON_BUTTON}
      >
        <Trash className="size-4" aria-hidden="true" />
      </button>
    </TooltipButton>
  );
}

function SkeletonRow() {
  return (
    <div className="flex shrink-0 items-start gap-3 px-4 py-3">
      <Skeleton
        width={16}
        height={16}
        borderRadius={4}
        containerClassName="mt-0.5 leading-none"
      />
      {/* The two line heights and the gap of ItemRow. */}
      <span className="flex flex-1 flex-col gap-0.5">
        <Skeleton height={14} width="75%" containerClassName="flex h-5 items-center" />
        <Skeleton height={11} width="45%" containerClassName="flex h-4 items-center" />
      </span>
    </div>
  );
}

/** The error of a read that failed, with a new try. */
function LoadErrorRow({ onRetry }: { onRetry: () => void }) {
  return (
    <InlineErrorRow
      className="m-4"
      message={msg("notifications.load_error")}
      action={
        <button
          type="button"
          onClick={onRetry}
          className="shrink-0 cursor-pointer font-medium text-foreground underline-offset-4 hover:underline"
        >
          {msg("notifications.retry")}
        </button>
      }
    />
  );
}

function SkeletonRows({ layoutKey, tab }: { layoutKey: string; tab: NotificationTab }) {
  const rows = useSkeletonRows(layoutKey, 56, 16);
  // The list was empty the last time, so its bone is the one line that it showed.
  if (rows === 0) {
    return (
      <SkeletonStatus>
        <p className="px-6 py-10 text-center text-sm">
          <TextBone>{msg(EMPTY_TEXT[tab])}</TextBone>
        </p>
      </SkeletonStatus>
    );
  }
  return (
    // On a first visit, enough rows to fill the tallest panel (the phone sheet); the rest clip.
    <SkeletonStatus className="h-full overflow-hidden">
      <div className="flex flex-col divide-y divide-border/30">
        {Array.from({ length: rows }, (_, i) => (
          <SkeletonRow key={i} />
        ))}
      </div>
    </SkeletonStatus>
  );
}

/** Asks for the next page once the end of the list scrolls into view. */
function LoadMoreSentinel({ inbox }: { inbox: Inbox }) {
  const ref = React.useRef<HTMLDivElement>(null);
  const { hasMore, loadingMore, loadMoreFailed, loadMore } = inbox;
  const wait = useWait({
    key: "notifications-page",
    active: loadingMore,
    failed: loadMoreFailed,
  });
  React.useEffect(() => {
    const node = ref.current;
    // After an error only the button asks again.
    if (!node || !hasMore || loadMoreFailed) return;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) loadMore();
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [hasMore, loadMoreFailed, loadMore]);
  if (!hasMore) return null;
  return (
    // The height of a row in both states: the next page starts where its skeleton was.
    <div ref={ref} className="min-h-16 border-t border-border/30">
      {loadingMore && (
        <SkeletonStatus>
          <SkeletonRow />
        </SkeletonStatus>
      )}
      <WaitProgress wait={wait} label={msg("share.loading")} className="mx-auto px-4 pb-3" />
      {loadMoreFailed && <LoadErrorRow onRetry={loadMore} />}
    </div>
  );
}

function PanelBody({
  inbox,
  tab,
  onTab,
  onOpenItem,
  onOpenSettings,
}: {
  inbox: Inbox;
  tab: NotificationTab;
  onTab: (tab: NotificationTab) => void;
  onOpenItem: (item: NotificationItem) => void;
  onOpenSettings: () => void;
}) {
  const reduceMotion = useReducedMotion();
  const layoutKey = `notifications:${tab}`;
  useRememberedCount(layoutKey, inbox.status === "ready" ? inbox.items.length : null);
  const wait = useWait({
    key: "notifications",
    subject: tab,
    active: inbox.loadingSince !== null && inbox.status === "loading",
    startedAt: inbox.loadingSince,
    failed: inbox.status !== "ready",
  });
  const unreadHere = tab === "focused" ? inbox.counts.focused : inbox.counts.everything;
  return (
    <div className="flex min-h-0 flex-1 flex-col [&_[role=tab]:focus-visible]:ring-ring [&_[role=tab]:focus-visible]:ring-offset-2 [&_[role=tab]:focus-visible]:ring-offset-background">
      <div className="flex items-center justify-between gap-2 border-b border-border/40 px-3 py-2">
        <SlidingRow
          activeKey={tab}
          pillClassName="rounded-lg bg-primary-fill"
          role="tablist"
          aria-label={msg("notifications.tab.label")}
          className="flex gap-1"
        >
          {TABS.map(({ value, icon: TabIcon, label, tip }) => {
            const active = value === tab;
            const unread = value === "focused" ? inbox.counts.focused : inbox.counts.everything;
            return (
              <TooltipButton
                key={value}
                dir={getActiveDir()}
                tooltip={<TooltipBody title={msg(label)} detail={msg(tip)} centered />}
              >
                <button
                  tabIndex={active ? 0 : -1}
                  onKeyDown={moveByArrowKeys}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  data-active={active}
                  aria-label={msg(label)}
                  onClick={() => onTab(value)}
                  className={cn(
                    ICON_BUTTON,
                    active && "text-white hover:bg-transparent hover:text-white",
                  )}
                >
                  <TabIcon
                    className="size-4"
                    weight={active ? "fill" : "bold"}
                    aria-hidden="true"
                  />
                  {unread > 0 && (
                    <span
                      className={cn(
                        "absolute end-1 top-1 size-1.5 rounded-full",
                        active ? "bg-white" : "bg-destructive",
                      )}
                      aria-hidden="true"
                    />
                  )}
                </button>
              </TooltipButton>
            );
          })}
        </SlidingRow>
        <div className="flex gap-1">
          <TooltipButton tooltip={msg("notifications.mark_all_read")}>
            <button
              type="button"
              aria-label={msg("notifications.mark_all_read")}
              onClick={inbox.markAllRead}
              disabled={unreadHere === 0}
              className={RINGED_ICON_BUTTON}
            >
              <Checks className="size-4" aria-hidden="true" />
            </button>
          </TooltipButton>
          <ClearAllButton
            key={tab}
            tab={tab}
            disabled={inbox.status !== "ready" || inbox.items.length === 0}
            onClear={inbox.clearAll}
          />
          <TooltipButton tooltip={msg("notifications.open_settings")}>
            <button
              type="button"
              aria-label={msg("notifications.open_settings")}
              onClick={onOpenSettings}
              className={RINGED_ICON_BUTTON}
            >
              <Gear className="size-4" aria-hidden="true" />
            </button>
          </TooltipButton>
        </div>
      </div>

      <div role="tabpanel" className="min-h-0 flex-1 overflow-y-auto overscroll-contain edge-fade-y">
        {inbox.status === "loading" ? (
          <div className="relative h-full">
            <SkeletonRows layoutKey={layoutKey} tab={tab} />
            <WaitProgress wait={wait} label={msg("share.loading")} floating />
          </div>
        ) : inbox.status === "error" ? (
          <LoadErrorRow onRetry={inbox.retry} />
        ) : (
          <AnimatePresence mode="wait" initial={false}>
            {inbox.items.length === 0 ? (
              <motion.p
                key="empty"
                initial={reduceMotion ? false : { opacity: 0 }}
                animate={{ opacity: 1 }}
                transition={{ duration: reduceMotion ? 0 : 0.2 }}
                className="px-6 py-10 text-center text-sm text-muted-foreground"
              >
                {msg(EMPTY_TEXT[tab])}
              </motion.p>
            ) : (
              <motion.div
                key="list"
                exit={{ opacity: 0, transition: { duration: reduceMotion ? 0 : 0.15 } }}
              >
                <ul className="flex flex-col divide-y divide-border/30">
                  <RowPresence key={tab}>
                    {inbox.items.map((item) => (
                      <ItemRow
                        key={item.id}
                        item={item}
                        onOpen={onOpenItem}
                        onRemove={inbox.remove}
                      />
                    ))}
                  </RowPresence>
                </ul>
                <LoadMoreSentinel inbox={inbox} />
              </motion.div>
            )}
          </AnimatePresence>
        )}
      </div>
    </div>
  );
}

function keepForToast(event: Event): void {
  if ((event.target as Element | null)?.closest?.("[data-modal-safe-portal]")) event.preventDefault();
}

/**
 * The header bell: an unread count over the inbox, opening a panel with a
 * Focused and an Everything view. A popover on larger screens, a
 * full-height sheet on phones.
 */
export function NotificationBell({ className: ownClass }: { className?: string }) {
  const className = cn(FOCUS_RING, ownClass);
  const { data: session, status } = useSession();
  const router = useRouter();
  const isPhone = useIsPhone();
  const { openTo } = useSettingsActions();
  const [open, setOpen] = React.useState(false);
  const [tab, setTab] = React.useState<NotificationTab>("focused");
  const inbox = useInbox({
    account: sessionIdentity(session),
    enabled: status === "authenticated",
    open,
    tab,
  });
  useNativeNotifications(status === "authenticated");

  if (status !== "authenticated") return null;

  const unread = inbox.counts.everything;
  const bellLabel =
    unread > 0
      ? formatMsg("notifications.bell.unread_aria", { count: String(unread) })
      : msg("notifications.bell.label");

  const openItem = (item: NotificationItem) => {
    inbox.markRead(item);
    if (!item.link) return;
    setOpen(false);
    if (/^https?:\/\//.test(item.link)) {
      window.open(item.link, "_blank", "noopener,noreferrer");
    } else {
      router.push(item.link);
    }
  };

  const openSettings = () => {
    setOpen(false);
    openTo("notifications");
  };

  const trigger = (
    <button
      type="button"
      aria-label={bellLabel}
      onClick={isPhone ? () => setOpen(true) : undefined}
      className={cn(ICON_BUTTON, "[&_.bg-destructive]:text-on-ink-fill", className)}
    >
      {/* The badge follows the icon, not the button: a touch button is much larger. */}
      <span className="relative inline-flex">
        <Bell className="size-4" aria-hidden="true" />
        {unread > 0 && (
          <CountBadge
            overlay
            className="start-[60%] end-auto -top-2.5 bg-destructive text-white dark:text-primary-foreground"
            aria-hidden="true"
          >
            {unread > 99 ? "99+" : unread}
          </CountBadge>
        )}
      </span>
    </button>
  );

  const body = (
    <PanelBody
      inbox={inbox}
      tab={tab}
      onTab={setTab}
      onOpenItem={openItem}
      onOpenSettings={openSettings}
    />
  );

  if (isPhone) {
    return (
      <>
        {trigger}
        <Sheet open={open} onOpenChange={setOpen}>
          <SheetContent
            side="bottom"
            className="h-dvh max-h-dvh gap-0 pt-12"
            onInteractOutside={keepForToast}
          >
            <SheetTitle className="sr-only">{msg("notifications.bell.label")}</SheetTitle>
            {body}
          </SheetContent>
        </Sheet>
      </>
    );
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <TooltipButton tooltip={msg("notifications.bell.label")}>
        <PopoverTrigger asChild>{trigger}</PopoverTrigger>
      </TooltipButton>
      <PopoverContent
        align="end"
        // Focus the panel, not its first button: that button's tooltip would
        // open on the focus the moment the panel opens.
        tabIndex={-1}
        onOpenAutoFocus={(e) => {
          e.preventDefault();
          (e.target as HTMLElement | null)?.focus({ preventScroll: true });
        }}
        // Undo sits outside the panel. Its press keeps the panel open, so the list comes back in view.
        onInteractOutside={keepForToast}
        className="flex h-[min(32rem,var(--radix-popover-content-available-height))] w-[380px] flex-col overflow-hidden p-0 outline-none"
      >
        {body}
      </PopoverContent>
    </Popover>
  );
}
