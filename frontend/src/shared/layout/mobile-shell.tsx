"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ChatsCircle, Compass, Gear, House, UserCircle, type FillableIcon } from "@/shared/ui/icons";
import { GlobalSearch } from "@/shared/layout/global-search";
import { AccountMenu } from "@/shared/layout/account-menu";
import { PageContainer } from "@/shared/layout/page-container";
import { useLocale } from "@/shared/providers";
import { dirForLocale } from "@/shared/lib/locale";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { APP_NAME } from "@/shared/lib/brand";
import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import { useKeyboardInset } from "@/shared/hooks/use-keyboard-inset";
import { JobsStreamProvider } from "@/shared/hooks/use-jobs-stream";
import {
  GeneralistPanel,
  GeneralistPanelProvider,
  WizardStateProvider,
  isGeneralistAgentEnabled,
} from "@/features/agent-panel";
import { HelpHost } from "@/features/ask-for-help";
import { IntakeHost } from "@/features/experience";
import { NotificationBell } from "@/features/notifications";
import { ChatHistoryButton } from "@/features/sidebar";

const HEADER_HEIGHT_PX = 53;
const TABBAR_HEIGHT_PX = 56;

const TAB_CLASS =
  "flex h-full w-full flex-col items-center justify-center gap-0.5 text-[0.6875rem] font-medium transition-colors duration-150 cursor-pointer focus-visible:outline-none focus-visible:bg-accent/60";

function TabLink({
  href,
  icon: TabIcon,
  label,
  active,
  setupAnchor,
}: {
  href: string;
  icon: FillableIcon;
  label: string;
  active: boolean;
  /** ``data-setup`` anchor for the tab a first-login setup stop points at. */
  setupAnchor?: string;
}) {
  return (
    <Link
      href={href}
      data-setup={setupAnchor}
      aria-current={active ? "page" : undefined}
      className={cn(TAB_CLASS, active ? "text-primary" : "text-muted-foreground")}
    >
      <TabIcon className="size-5" weight={active ? "fill" : "bold"} aria-hidden="true" />
      {label}
    </Link>
  );
}

/**
 * The phone shell (viewport ≤767px): a slim top bar (wordmark + search), the
 * page, and a bottom tab bar — Home, Explore, Chats (with the agent), Account. No sidebar, no
 * ambient orbs, no tutorial chrome. Every route remains accessible; authoring
 * surfaces share the desktop web implementation.
 * Providers mirror the desktop shell so streams and the agent panel behave the
 * same on both.
 */
export function MobileShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { locale } = useLocale();
  const dir = dirForLocale(locale);
  const generalistEnabled = isGeneralistAgentEnabled();
  // A browser that used a pairing link works with the chats only.
  const paired = usePairedBrowser();
  // Null while the on-screen keyboard is closed.
  const keyboardInset = useKeyboardInset();

  const shell = (
    <div
      className="flex min-h-dvh flex-col"
      style={{
        ["--header-height" as string]: `${HEADER_HEIGHT_PX}px`,
        // With the keyboard open the tab bar gives its room to the page, and the chat ends
        // where the keyboard starts.
        ["--tabbar-height" as string]:
          keyboardInset === null
            ? `calc(${TABBAR_HEIGHT_PX}px + env(safe-area-inset-bottom))`
            : `${keyboardInset}px`,
      }}
    >
      <header
        className="fixed inset-x-0 top-0 z-30 flex h-[var(--header-height)] items-center justify-between border-b border-border/40 bg-background/80 px-2 backdrop-blur-xl"
        dir="ltr"
      >
        <Link
          href="/"
          className="inline-flex items-center text-sm font-bold uppercase tracking-[0.14em] text-foreground"
          style={{ fontFamily: "var(--font-ui)" }}
        >
          {APP_NAME}
        </Link>
        <div className="flex items-center gap-1">
          {/* The phone has no sidebar, so the chat list opens from here. */}
          {generalistEnabled && pathname === "/chat" && <ChatHistoryButton />}
          <GlobalSearch />
          {!paired && <NotificationBell />}
        </div>
      </header>

      <main
        className="page-step-back min-w-0 flex-1 pt-[var(--header-height)] pb-[var(--tabbar-height)]"
        dir={dir}
      >
        {/* The chat fills the whole area, as in the desktop shell. */}
        {pathname === "/chat" ? children : <PageContainer>{children}</PageContainer>}
      </main>

      <nav
        aria-label={msg("mobile.nav.aria")}
        data-toast-clearance
        className={cn(
          "fixed inset-x-0 bottom-0 z-30 border-t border-border/40 bg-background/90 pb-[env(safe-area-inset-bottom)] backdrop-blur-xl",
          keyboardInset !== null && "hidden",
        )}
        dir={dir}
      >
        <ul className={cn("grid h-[56px]", paired ? "grid-cols-2" : generalistEnabled ? "grid-cols-4" : "grid-cols-3")}>
          {!paired && (
            <>
              <li>
                <TabLink
                  href="/"
                  icon={House}
                  label={msg("mobile.nav.home")}
                  active={pathname === "/"}
                />
              </li>
              <li>
                <TabLink
                  href="/explore"
                  icon={Compass}
                  label={msg("sidebar.nav.explore")}
                  active={pathname.startsWith("/explore")}
                />
              </li>
            </>
          )}
          {generalistEnabled && (
            <li>
              <TabLink
                href="/chat"
                icon={ChatsCircle}
                label={msg("sidebar.mode.chats")}
                active={pathname === "/chat"}
                setupAnchor="agent"
              />
            </li>
          )}
          <li>
            <AccountMenu
              align="end"
              trigger={
                <button
                  type="button"
                  aria-label={msg(paired ? "app.shell.account.settings" : "app.shell.account.aria")}
                  className={cn(TAB_CLASS, "text-muted-foreground")}
                >
                  {paired ? (
                    <Gear className="size-5" aria-hidden="true" />
                  ) : (
                    <UserCircle className="size-5" aria-hidden="true" />
                  )}
                  {msg(paired ? "app.shell.account.settings" : "mobile.nav.account")}
                </button>
              }
            />
          </li>
        </ul>
      </nav>
    </div>
  );

  // The shared wizard state is mounted with or without the agent: the
  // first-login setup prefills the wizard through it either way.
  if (!generalistEnabled) {
    return (
      <WizardStateProvider>
        <JobsStreamProvider>{shell}</JobsStreamProvider>
        <IntakeHost />
        <React.Suspense fallback={null}>
          <HelpHost />
        </React.Suspense>
      </WizardStateProvider>
    );
  }

  return (
    <WizardStateProvider>
      <GeneralistPanelProvider>
        <JobsStreamProvider>{shell}</JobsStreamProvider>
        <GeneralistPanel />
        <IntakeHost />
        <React.Suspense fallback={null}>
          <HelpHost />
        </React.Suspense>
      </GeneralistPanelProvider>
    </WizardStateProvider>
  );
}
