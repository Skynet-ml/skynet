"use client";

import type { ReactNode } from "react";
import { motion, useReducedMotion } from "motion/react";

import { SETTINGS_TABS } from "@/features/settings";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { HIGHLIGHT_TRANSITION } from "@/shared/ui/motion";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/shared/ui/primitives/dialog";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/shared/ui/primitives/tabs";
import { SearchInput } from "@/shared/ui/search-input";

export type Tab = keyof typeof SETTINGS_TABS;

const GROUPS = ["account", "workflows", "integrations", "billing"] as const;
const TABS = Object.keys(SETTINGS_TABS) as Tab[];
const RAIL_ITEM =
  "h-auto min-h-[44px] w-full flex-none justify-start gap-2.5 rounded-soft px-3 py-2 font-medium text-sidebar-foreground/60 data-[state=inactive]:hover:bg-sidebar-accent/40 data-[state=inactive]:hover:text-sidebar-foreground data-[state=active]:bg-transparent data-[state=active]:border-transparent data-[state=active]:font-medium data-[state=active]:text-primary-foreground data-[state=active]:hover:text-primary-foreground max-md:w-auto! md:min-h-0 [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]";

const showTab = (mark: HTMLElement | null) =>
  mark?.scrollIntoView({ block: "nearest", inline: "nearest" });

/** A copy of the frame of `SettingsModal`, which itself needs an account and the network. */
export function SettingsFrame({
  tab,
  onTab,
  children,
}: {
  tab: Tab;
  onTab: (tab: Tab) => void;
  children: ReactNode;
}) {
  const still = useReducedMotion();
  return (
    <Dialog open modal={false}>
      <DialogContent
        onOpenAutoFocus={(event) => event.preventDefault()}
        onInteractOutside={(event) => event.preventDefault()}
        className={cn(
          "max-h-[calc(100dvh-1rem)] w-[calc(100vw-1rem)] gap-0 overflow-hidden p-0 sm:max-w-4xl",
          "[--dialog-close-y:1.467rem] sm:[--dialog-close-y:1.717rem] any-pointer-coarse:[--dialog-close-y:30px]",
          // Only here: leaves the bar of the preview page free on a phone.
          "max-md:mt-12",
        )}
      >
        <DialogHeader className="border-b border-border/40 px-4 py-3 pe-12 any-pointer-coarse:h-[60px] any-pointer-coarse:justify-center sm:px-5 sm:py-4">
          <DialogTitle>{msg("settings.title")}</DialogTitle>
        </DialogHeader>
        <Tabs
          orientation="vertical"
          value={tab}
          onValueChange={(next) => onTab(next as Tab)}
          className="flex h-[calc(100dvh-5.75rem)] max-h-[680px] max-md:h-[calc(100dvh-11.5rem)]! min-h-0 flex-col gap-0 sm:h-[min(72dvh,680px)] md:flex-row"
        >
          <div className="flex shrink-0 flex-col border-b border-border/40 md:w-[220px] md:border-b-0 md:border-e">
            <div className="px-3 pt-3">
              <SearchInput
                size="sm"
                placeholder={msg("settings.search.placeholder")}
                aria-label={msg("settings.search.placeholder")}
              />
            </div>
            <TabsList
              aria-label={msg("settings.title")}
              className="relative flex h-auto w-full shrink-0 items-stretch justify-start gap-1 overflow-x-auto rounded-none border-0 bg-transparent px-3 py-3 shadow-none no-scrollbar max-md:edge-fade-x md:edge-fade-y max-md:flex-row! md:min-h-0 md:flex-1 md:overflow-x-visible md:overflow-y-auto"
            >
              {GROUPS.map((group) => (
                <div key={group} className="contents md:block">
                  <p className="hidden px-3 pb-1 pt-3 text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground first:pt-1 md:block">
                    {msg(`settings.group.${group}`)}
                  </p>
                  {TABS.filter((name) => SETTINGS_TABS[name].group === group).map((name) => {
                    const { icon: Icon, labelKey } = SETTINGS_TABS[name];
                    return (
                      <TabsTrigger key={name} value={name} className={RAIL_ITEM}>
                        {name === tab && (
                          <motion.div
                            ref={showTab}
                            layoutId="settings-rail-active"
                            className="absolute inset-0 rounded-soft bg-primary-fill"
                            transition={still ? { duration: 0 } : HIGHLIGHT_TRANSITION}
                          />
                        )}
                        <span className="relative z-10 flex min-w-0 flex-1 items-center gap-2.5">
                          <Icon aria-hidden="true" className="size-4 shrink-0" />
                          <span className="flex-1 truncate text-start md:whitespace-normal">
                            {msg(labelKey)}
                          </span>
                        </span>
                      </TabsTrigger>
                    );
                  })}
                </div>
              ))}
            </TabsList>
          </div>
          <div
            data-body
            className="min-w-0 flex-1 overscroll-contain overflow-y-auto px-4 py-4 md:px-6 md:py-5"
          >
            <TabsContent value={tab}>{children}</TabsContent>
          </div>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}
