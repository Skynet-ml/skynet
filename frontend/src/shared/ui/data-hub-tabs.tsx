"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { motion, useReducedMotion } from "motion/react";
import { Database } from "@/shared/ui/icons";

import {
  UNDERLINE_TABS_LIST_CLASS,
  UNDERLINE_TABS_TRIGGER_CLASS,
  Tabs,
  TabsList,
  TabsTrigger,
} from "@/shared/ui/primitives/tabs";
import { msg } from "@/shared/lib/messages";

/**
 * The Data hub tab bar above the dataset library (/datasets). Deeper surfaces,
 * such as the dataset editor, drop it. Uses the same tab system as the
 * dashboard's jobs/analytics tabs; selecting a tab navigates to its route,
 * with the underline sliding optimistically before the route swap.
 */
export function DataHubTabs({ active }: { active: "datasets" }) {
  const router = useRouter();
  const prefersReducedMotion = useReducedMotion();
  const [value, setValue] = React.useState<string>(active);

  React.useEffect(() => {
    setValue(active);
  }, [active]);

  const tabPillTransition = prefersReducedMotion
    ? { duration: 0 }
    : { type: "tween" as const, duration: 0.2, ease: [0.2, 0.8, 0.2, 1] as const };

  const tabs = [
    { key: "datasets", href: "/datasets", label: msg("sidebar.nav.datasets"), Icon: Database },
  ] as const;

  return (
    <Tabs
      value={value}
      onValueChange={(next) => {
        setValue(next);
        const target = tabs.find((tab) => tab.key === next);
        if (target && next !== active) router.push(target.href);
      }}
      className="mb-5"
    >
      <TabsList aria-label={msg("sidebar.nav.data")} className={UNDERLINE_TABS_LIST_CLASS}>
        {tabs.map(({ key, label, Icon }) => (
          <TabsTrigger key={key} value={key} className={UNDERLINE_TABS_TRIGGER_CLASS}>
            {value === key && (
              <motion.span
                layoutId="dataHubTabPill"
                transition={tabPillTransition}
                className="absolute inset-x-0 -bottom-px z-0 h-0.5 bg-primary"
                aria-hidden="true"
              />
            )}
            <span className="relative z-10 inline-flex items-center gap-1.5">
              <Icon className="size-3.5" />
              {label}
            </span>
          </TabsTrigger>
        ))}
      </TabsList>
    </Tabs>
  );
}
