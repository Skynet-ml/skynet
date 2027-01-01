"use client";

import { isGeneralistAgentEnabled } from "@/shared/lib/generalist-flag";
import { useSkeletonRows } from "@/shared/lib/layout-hint";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { cn } from "@/shared/lib/utils";
import { PageContainer } from "@/shared/layout/page-container";
import { BACK_FORWARD_GAP_CSS } from "@/shared/layout/shell-nav-layout";
import { SEARCH_BAR_CLASS } from "@/shared/ui/search-input";
import { Bone, IconBone, IconButtonBone } from "@/shared/ui/skeleton";

const HEADER_CLASS = "h-[53px] shrink-0 border-b border-border/40 px-2";
const NAV_WIDTHS = ["w-28", "w-20", "w-16"];
const LIST_WIDTHS = ["w-[90%]", "w-3/4", "w-[82%]", "w-[68%]", "w-[85%]"];
const LINE_WIDTHS = ["w-11/12", "w-4/5", "w-full", "w-3/5"];

/** The bones of one text line: `box` holds the line height, so nothing moves when the text lands. */
function LineBone({ box, width }: { box: string; width: string }) {
  return (
    <span className={cn("flex items-center", box)}>
      <Bone className={cn("h-3", width)} />
    </span>
  );
}

/**
 * The expanded sidebar before its code loads, at the width the shell reserves
 * for it: the pages, the mode toggle, a list and the account row. Phones have
 * no sidebar on the page, so it shows from md up.
 */
export function SidebarSkeleton() {
  // The storage meter shows only for an account with a budget; the last answer says so.
  const storage = useSkeletonRows("storage-meter", 44, 0) > 0 && !isLocalMode();
  return (
    <div
      aria-hidden="true"
      className="hidden h-full shrink-0 flex-col overflow-hidden border-e border-sidebar-border/60 bg-sidebar md:flex"
      style={{ width: "var(--app-sidebar-width, min(291px, 40vw, 92vw))" }}
    >
      <div className="flex flex-col gap-0.5 px-3 pb-3 pt-3">
        {NAV_WIDTHS.map((width) => (
          <div
            key={width}
            className="flex min-h-[44px] items-center justify-between gap-2.5 ps-2.5 pe-1.5 lg:min-h-9"
          >
            <Bone className={cn("h-3.5", width)} />
            <span className="flex size-6 items-center justify-center">
              <IconBone />
            </span>
          </div>
        ))}
      </div>
      {isGeneralistAgentEnabled() && (
        <div className="mx-3 flex gap-1 rounded-[calc(var(--radius-soft)+0.25rem)] border border-sidebar-border/50 bg-muted/70 p-1">
          {[0, 1].map((segment) => (
            <div
              key={segment}
              className="flex min-h-[44px] flex-1 items-center justify-center lg:min-h-8"
            >
              <IconBone />
            </div>
          ))}
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-hidden px-3 pb-2">
        <div className="flex items-center gap-1.5 px-2 py-1.5 text-[0.625rem]">
          <IconBone className="size-3" />
          <LineBone box="h-[1lh]" width="w-16" />
        </div>
        {LIST_WIDTHS.map((width) => (
          <div
            key={width}
            className="flex min-h-[44px] items-center py-1.5 ps-2.5 pe-3.5 lg:mb-0.5 lg:min-h-8 any-pointer-coarse:min-h-[44px]"
          >
            <Bone className={cn("h-3", width)} />
          </div>
        ))}
      </div>
      <div className="border-t border-sidebar-border/60">
        {storage && (
          <div className="min-h-[44px] px-3 pt-3 pb-1 lg:min-h-0">
            <Bone className="h-1.5 w-full rounded-none" />
            <div className="mt-1.5 text-[0.6875rem]">
              <LineBone box="h-[1lh]" width="w-3/5" />
            </div>
          </div>
        )}
        <div className="p-2">
          <div className="flex items-center gap-2.5 px-2 py-1.5">
            <Bone className="size-7 rounded-full" />
            <div className="flex min-w-0 flex-1 flex-col leading-tight">
              <LineBone box="h-[1lh] text-sm leading-tight" width="w-24" />
              <LineBone box="h-[1lh] text-xs leading-tight" width="w-36" />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

/** The sidebar toggle with Back and Forward, as in ShellNavControls. */
function NavControlBones() {
  return (
    <div className="hidden items-center md:flex">
      <IconButtonBone />
      <div
        className="app-shell-nav-gap flex items-center gap-2"
        style={{ marginInlineStart: BACK_FORWARD_GAP_CSS }}
      >
        <IconButtonBone className="size-7" />
        <IconButtonBone className="size-7" />
      </div>
    </div>
  );
}

/** A page of any kind: its title and text, in the box every page has. */
function PageBones() {
  const lines = LINE_WIDTHS.map((width) => <Bone key={width} className={cn("h-3.5", width)} />);
  return (
    <PageContainer>
      <div className="space-y-8">
        <Bone className="h-7 w-2/5" />
        <div className="space-y-3">{lines}</div>
        <Bone className="h-48 w-full" />
        <div className="space-y-3">{lines}</div>
      </div>
    </PageContainer>
  );
}

/** MobileShell: the app name and two buttons above the page, the tab bar below it. */
function PhoneSkeleton() {
  return (
    <div className="flex h-dvh flex-col overflow-hidden md:hidden">
      <div className={cn(HEADER_CLASS, "flex items-center justify-between")} dir="ltr">
        <Bone className="h-3.5 w-20" />
        <div className="flex items-center gap-1">
          <div className={cn(SEARCH_BAR_CLASS, "flex size-[44px] items-center justify-center")}>
            <IconBone />
          </div>
          <IconButtonBone />
        </div>
      </div>
      <div className="min-h-0 min-w-0 flex-1 overflow-hidden">
        <PageBones />
      </div>
      <div className="shrink-0 border-t border-border/40 pb-[env(safe-area-inset-bottom)]">
        <div
          className={cn("grid h-[56px]", isGeneralistAgentEnabled() ? "grid-cols-4" : "grid-cols-3")}
        >
          {Array.from({ length: isGeneralistAgentEnabled() ? 4 : 3 }, (_, tab) => (
            <div
              key={tab}
              className="flex flex-col items-center justify-center gap-0.5 text-[0.6875rem]"
            >
              <IconBone className="size-5" />
              <LineBone box="h-[1lh]" width="w-10" />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

/** AppShell from md up: the header across the top, the sidebar beside the page. */
function DesktopSkeleton() {
  return (
    <div className="hidden h-dvh flex-col overflow-hidden md:flex">
      <div
        className={cn(
          HEADER_CLASS,
          "app-shell-header grid grid-cols-[minmax(max-content,1fr)_auto_minmax(max-content,1fr)] items-center sm:px-4",
        )}
        // Like the real header, which keeps its sides in every language.
        dir="ltr"
      >
        <div className="flex items-center">
          <div className="rtl:hidden">
            <NavControlBones />
          </div>
        </div>
        <div className="flex justify-center px-2">
          <div
            className={cn(
              SEARCH_BAR_CLASS,
              "flex size-[44px] items-center justify-center px-2.5 lg:h-8 lg:w-96 lg:justify-between",
            )}
          >
            <IconBone />
            <Bone className="hidden h-3 w-32 lg:block" />
          </div>
        </div>
        <div className="flex items-center gap-1.5 justify-self-end">
          <div className="hidden rtl:block" dir="rtl">
            <NavControlBones />
          </div>
          {!isLocalMode() && (
            <Bone className="h-[26px] w-16 rounded-none any-pointer-coarse:h-[44px]" />
          )}
          <IconButtonBone />
        </div>
      </div>
      <div className="flex min-h-0 flex-1">
        <SidebarSkeleton />
        <div className="page-gradient min-w-0 flex-1 overflow-hidden">
          <PageBones />
        </div>
      </div>
    </div>
  );
}

/**
 * The app before it knows the session, with the measures of the real shells
 * (AppShell and MobileShell), so nothing jumps when the app appears. CSS picks
 * the shell, because the server draws this page too.
 */
export function AppSkeleton() {
  return (
    <>
      <PhoneSkeleton />
      <DesktopSkeleton />
    </>
  );
}
