"use client";

import * as React from "react";
import dynamic from "next/dynamic";
import { usePathname } from "next/navigation";
import { useSession } from "next-auth/react";
import { motion } from "motion/react";
import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import { List } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { GlobalSearch } from "@/shared/layout/global-search";
import { HistorySwipe } from "@/shared/layout/history-swipe";
import { ShellNavControls } from "@/shared/layout/shell-nav-controls";
import { useLocale } from "@/shared/providers";
import { pressesCommand } from "@/shared/lib/key-rules";
import { dirForLocale } from "@/shared/lib/locale";
import { msg } from "@/shared/lib/messages";
import { WORKSPACE_AREAS, moveAreaFocus } from "@/shared/lib/area-focus";
import { revealFocused } from "@/shared/lib/reveal-focused";
import { JobsStreamProvider } from "@/shared/hooks/use-jobs-stream";
import { PageContainer } from "@/shared/layout/page-container";
import { MobileShell } from "@/shared/layout/mobile-shell";
import { PopOutShell } from "@/shared/layout/pop-out-shell";
import { SessionGate } from "@/shared/layout/session-gate";
import { SidebarSkeleton } from "@/shared/layout/app-skeleton";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { whenOnline } from "@/shared/lib/when-online";
import { useIsPhone } from "@/shared/hooks/use-device-class";
import { BalanceChip } from "@/features/billing";
import { NotificationBell } from "@/features/notifications";
import { ResourceModeSwitch } from "@/shared/ui/resource-mode-switch";
import {
  GeneralistPanel,
  GeneralistPanelProvider,
  PageFolderPicker,
  WizardStateProvider,
  isGeneralistAgentEnabled,
} from "@/features/agent-panel";
import { BrowserPrefsHost } from "@/features/artifacts/tabs/browser-prefs-host";
import { HelpHost } from "@/features/ask-for-help";
import { InterfaceRelay } from "@/features/custom-frontends";
import { QuitNoticeHost } from "@/features/desktop-behaviour";
import { LoadNotice } from "@/features/keep-awake";
import { JoinNotice } from "@/features/t3-connect";
import { KeybindingsHost } from "@/features/keybindings";
import { IntakeHost } from "@/features/experience";
import { MoveChatHost } from "@/features/machine-handoff";
import { useOwnPopOutChat } from "@/features/pop-out";

// The rail's bones hold its place (the width .app-main already reserves)
// while the chunk loads, so the md+ rail doesn't pop in beside the page.
const Sidebar = dynamic(
  async () => {
    // Offline this load fails, and the error page then replaces the offline page.
    await whenOnline();
    return (await import("@/features/sidebar")).Sidebar;
  },
  {
    ssr: false,
    loading: () => <SidebarSkeleton />,
  },
);

const HEADER_HEIGHT_PX = 53;
const SIDEBAR_ID = "app-sidebar";
const DESKTOP_BP = "(min-width: 768px)";

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { locale } = useLocale();
  const dir = dirForLocale(locale);
  const isPhone = useIsPhone();
  const { status } = useSession();
  const popOutChat = useOwnPopOutChat();
  const paired = usePairedBrowser();
  const [hadSession, setHadSession] = React.useState(status === "authenticated");
  if (status === "authenticated" && !hadSession) setHadSession(true);
  // A page that lost its session is not a signed-out visit, and the Mac app has
  // no signed-out pages: neither may show the public view below.
  const publicVisit = status === "unauthenticated" && !hadSession && !isLocalMode();

  React.useEffect(() => {
    document.addEventListener("focusin", revealFocused);
    return () => document.removeEventListener("focusin", revealFocused);
  }, []);

  if (pathname === "/download") {
    return (
      <div className="min-h-dvh" dir={dir}>
        {children}
      </div>
    );
  }

  // Shared-optimization pages render bare — no sidebar, agent panel, or other
  // app chrome — to keep the focus on the shared item. The recipient is still
  // authenticated (the route is login-gated like the rest of the app).
  if (pathname.startsWith("/share/")) {
    return (
      <main className="min-h-dvh" dir={dir}>
        {children}
      </main>
    );
  }

  // A signed-out visitor on a public (Explore-corpus) run gets the same bare
  // treatment as /share: the chrome's data surfaces (sidebar, agent panel)
  // all assume a bearer and would just 401. The session is server-resolved
  // (layout passes it into SessionProvider), so status never flashes through
  // "loading" and the branch is stable from first render.
  if (pathname.startsWith("/optimizations/") && publicVisit) {
    return (
      <main className="min-h-dvh" dir={dir}>
        {children}
      </main>
    );
  }

  // The signed-out landing page at "/" ships its own header and footer (SKY-922).
  if (pathname === "/" && publicVisit) {
    return (
      <main className="min-h-dvh" dir={dir}>
        {children}
      </main>
    );
  }

  // A prompt link opens the desktop app from here, so its reader needs no account.
  if (pathname === "/new" && publicVisit) {
    return (
      <main className="min-h-dvh" dir={dir}>
        {children}
      </main>
    );
  }

  // The Mac link and MCP agent consent pages are single focused decisions, like /login.
  if (pathname === "/login" || pathname === "/desktop/link" || pathname === "/mcp/authorize") {
    return (
      <main className="min-h-dvh" dir={dir}>
        {children}
      </main>
    );
  }

  // The legal pages and the blog are public, standalone documents that ship
  // their own header, so they render bare (no sidebar or app chrome). They
  // follow the UI locale, so they take its text direction.
  if (pathname === "/terms" || pathname === "/privacy" || pathname === "/blog" || pathname.startsWith("/blog/")) {
    return (
      <main className="min-h-dvh" dir={dir}>
        {children}
      </main>
    );
  }

  // The public docs ship their own header, page list and search, and set their
  // own lang and dir from the URL (/docs or /docs/he), not the UI locale.
  // The docs frame has its own <main>, so this wrapper is a plain div.
  if (pathname === "/docs" || pathname.startsWith("/docs/")) {
    return <div className="min-h-dvh">{children}</div>;
  }

  // Every page below needs a signed-in user.
  if (status !== "authenticated") return <SessionGate />;

  // A small chat window of the Mac app shows only its chat.
  if (popOutChat !== null) {
    return (
      <PopOutShell chat={popOutChat} dir={dir}>
        {children}
      </PopOutShell>
    );
  }

  // Phones get the view-first shell (bottom tabs, no sidebar); see mobile-shell.tsx.
  return (
    <>
      <InterfaceRelay />
      {paired && <PageFolderPicker />}
      {isPhone ? <MobileShell>{children}</MobileShell> : <ShellChrome>{children}</ShellChrome>}
    </>
  );
}

function ShellChrome({ children }: { children: React.ReactNode }) {
  const paired = usePairedBrowser();
  const [sidebarOpen, setSidebarOpen] = React.useState(false);
  const [isDesktop, setIsDesktop] = React.useState(false);
  const pathname = usePathname();
  const { locale } = useLocale();
  const dir = dirForLocale(locale);
  const isRtl = dir === "rtl";
  const generalistEnabled = isGeneralistAgentEnabled();
  const progressRef = React.useRef<HTMLDivElement>(null);

  React.useEffect(() => {
    setSidebarOpen(false);
  }, [pathname]);

  React.useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setSidebarOpen(false);
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, []);

  // F6 goes round the areas, only in the desktop app: a browser owns F6. It runs before the
  // terminal and the editors, which would take the key.
  React.useEffect(() => {
    if (!window.skynetDesktop) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.isComposing) return;
      const f6 = e.key === "F6" && !e.ctrlKey && !e.metaKey && !e.altKey;
      const next = pressesCommand(e, "workspace.focusNext", f6 && !e.shiftKey);
      if (!next && !pressesCommand(e, "workspace.focusPrevious", f6 && e.shiftKey)) return;
      e.preventDefault();
      e.stopPropagation();
      moveAreaFocus(next ? 1 : -1);
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);

  React.useEffect(() => {
    const mq = window.matchMedia(DESKTOP_BP);
    const update = () => setIsDesktop(mq.matches);
    update();
    mq.addEventListener("change", update);
    return () => mq.removeEventListener("change", update);
  }, []);

  React.useEffect(() => {
    const el = progressRef.current;
    if (!el) return;
    const onScroll = () => {
      const scrollTop = document.documentElement.scrollTop || document.body.scrollTop;
      const scrollHeight =
        document.documentElement.scrollHeight - document.documentElement.clientHeight;
      const progress = scrollHeight > 0 ? scrollTop / scrollHeight : 0;
      el.style.setProperty("--scroll-progress", String(Math.min(progress, 1)));
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  const sidebarHidden = !isDesktop && !sidebarOpen;

  const shell = (
    <div
      className="flex min-h-dvh flex-col"
      style={{ ["--header-height" as string]: `${HEADER_HEIGHT_PX}px` }}
    >
      <div ref={progressRef} className="scroll-progress" aria-hidden="true" />

      <div className="ambient-bg" aria-hidden="true">
        <div className="orb orb-2" />
        <div className="orb orb-3" />
        <div className="orb orb-4" />
      </div>

      <motion.header
        initial={{ opacity: 0, y: -10 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.5, ease: [0.16, 1, 0.3, 1] }}
        className="app-shell-header fixed inset-x-0 top-0 z-30 grid h-[var(--header-height)] grid-cols-[minmax(max-content,1fr)_auto_minmax(max-content,1fr)] items-center border-b border-border/40 bg-background/60 px-2 py-0 backdrop-blur-2xl backdrop-saturate-[1.8] sm:px-4"
        dir="ltr"
        style={{
          borderImage:
            "linear-gradient(to right, transparent, var(--border) 20%, var(--border) 80%, transparent) 1",
        }}
      >
        <div className="flex items-center gap-2 cursor-default">
          {/* The toggle and Back/Forward sit above the sidebar, at the
              inline-start edge: here in LTR, in the end group in RTL. */}
          {!isRtl && (
            <ShellNavControls dir={dir} sidebarId={SIDEBAR_ID} />
          )}
        </div>

        {/* The side columns share the free width equally, so the search stays at
            the header's true center. A side column never shrinks below its
            controls, so a long label moves the search instead of covering it. */}
        <div className="flex justify-center px-2">
          <GlobalSearch />
        </div>

        <div className="flex items-center justify-self-end gap-1.5" dir={dir}>
          {isRtl && (
            <ShellNavControls dir={dir} sidebarId={SIDEBAR_ID} />
          )}
          {/* The balance and the notifications belong to the account, which a paired browser does not have. */}
          {!paired && (
            <>
              <ResourceModeSwitch />
              <BalanceChip />
              <NotificationBell />
            </>
          )}
          <Button
            type="button"
            variant="ghost"
            size="icon"
            onClick={() => setSidebarOpen(true)}
            className="md:hidden"
            aria-label={msg("app.shell.menu")}
            aria-expanded={sidebarOpen}
            aria-controls={SIDEBAR_ID}
          >
            <List className="size-5" />
          </Button>
        </div>
      </motion.header>

      {/* The header is position:fixed, so it's out of flow — reserve its height
          here so content starts below it. The fixed sidebar inside this row is
          unaffected by the padding and stays pinned at top:var(--header-height). */}
      <div className="flex flex-1 pt-[var(--header-height)]" dir={dir}>
        <button
          type="button"
          aria-label={msg("app.shell.menu_close")}
          onClick={() => setSidebarOpen(false)}
          className={`fixed inset-0 z-40 bg-black/50 md:hidden transition-all duration-300 ease-out ${sidebarOpen ? "opacity-100" : "opacity-0 pointer-events-none"}`}
          tabIndex={sidebarOpen ? 0 : -1}
          aria-hidden={!sidebarOpen}
        />

        <main
          {...WORKSPACE_AREAS.page}
          className="app-main page-step-back flex-1 overflow-auto min-w-0 page-gradient"
        >
          {/* The full-screen chat fills the whole area. */}
          {pathname === "/chat" ? children : <PageContainer>{children}</PageContainer>}
        </main>

        {/* The sidebar lives after <main> in source order (content-first for
            assistive tech) but renders at the inline-start edge — right in
            Hebrew/RTL, left in English/LTR. On md+ it's position:fixed below the
            header: a locked rail that never scrolls with the page, with <main>
            reserving its width via the --app-sidebar-width inline margin. Below md
            it's an off-canvas drawer pinned to that same inline-start edge. */}
        <div
          id={SIDEBAR_ID}
          {...WORKSPACE_AREAS.sidebar}
          className={`fixed inset-y-0 ${isRtl ? "right-0" : "left-0"} z-50 transform transition-all duration-300 ease-[cubic-bezier(0.16,1,0.3,1)] md:top-[var(--header-height)] md:z-10 md:translate-x-0 md:shadow-none ${sidebarOpen ? "translate-x-0" : isRtl ? "translate-x-full" : "-translate-x-full"}`}
          aria-hidden={sidebarHidden ? true : undefined}
        >
          <Sidebar />
        </div>
      </div>

      <HistorySwipe />
    </div>
  );

  // The shared wizard state is mounted with or without the agent: the
  // first-login setup prefills the wizard through it either way.
  if (!generalistEnabled) {
    return (
      <WizardStateProvider>
        <JobsStreamProvider>{shell}</JobsStreamProvider>
        <IntakeHost />
        <QuitNoticeHost />
        <KeybindingsHost />
        <BrowserPrefsHost />
        <LoadNotice />
        <JoinNotice />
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
        <QuitNoticeHost />
        <KeybindingsHost />
        <BrowserPrefsHost />
        <LoadNotice />
        <JoinNotice />
        <MoveChatHost />
        <React.Suspense fallback={null}>
          <HelpHost />
        </React.Suspense>
      </GeneralistPanelProvider>
    </WizardStateProvider>
  );
}
