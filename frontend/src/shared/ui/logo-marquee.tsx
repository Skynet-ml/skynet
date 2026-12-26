import type { ReactNode } from "react";

import { cn } from "@/shared/lib/utils";

export interface MarqueeItem {
  id: string;
  name: string;
  logo: ReactNode;
}

// A short list repeats until one turn is wider than the widest settings page.
const MIN_ITEMS = 14;
const SECONDS_PER_ITEM = 3;

/**
 * A band of logos that moves by itself and stops under the pointer. It is decoration:
 * the page lists the same items below it, so screen readers skip it.
 */
export function LogoMarquee({ items }: { items: MarqueeItem[] }) {
  // Keeps its place while the items load.
  if (items.length === 0) return <div aria-hidden="true" className="h-11" />;
  const turns = Math.ceil(MIN_ITEMS / items.length);
  const row = Array.from({ length: turns }, () => items).flat();
  return (
    <div
      aria-hidden="true"
      className="group/marquee h-11 select-none overflow-hidden duration-300 animate-in fade-in [mask-image:linear-gradient(to_right,transparent,black_10%,black_90%,transparent)] motion-reduce:animate-none"
    >
      <div
        className={cn(
          "flex w-max animate-[logo-marquee_60s_linear_infinite] rtl:[--marquee-dir:-1]",
          "group-hover/marquee:[animation-play-state:paused] motion-reduce:animate-none",
        )}
        style={{ animationDuration: `${row.length * SECONDS_PER_ITEM}s` }}
      >
        {[0, 1].map((copy) => (
          <div key={copy} className="flex shrink-0 gap-2 pe-2">
            {row.map((item, index) => (
              <div
                key={`${index}:${item.id}`}
                className="flex h-11 shrink-0 items-center gap-2 rounded-lg border border-border/50 px-3"
              >
                <span className="flex size-5 shrink-0 items-center justify-center">
                  {item.logo}
                </span>
                <span dir="auto" className="whitespace-nowrap text-sm font-medium text-foreground">
                  {item.name}
                </span>
              </div>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}
