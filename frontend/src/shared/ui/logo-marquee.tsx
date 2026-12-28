import type { ReactNode } from "react";

import { cn } from "@/shared/lib/utils";
import { Bone } from "@/shared/ui/skeleton";

export interface MarqueeItem {
  id: string;
  name: string;
  logo: ReactNode;
}

const ROWS = 4;
// A short row repeats until one turn is wider than the widest settings page.
const MIN_ITEMS = 14;
const SECONDS_PER_ITEM = 3;
const FRAME =
  "h-50 select-none overflow-clip [mask-image:linear-gradient(to_right,transparent,black_10%,black_90%,transparent)]";
const CHIP = "flex h-11 shrink-0 items-center gap-2 rounded-lg border border-border/50 px-3";
// The name widths of the bones, as uneven as real names.
const NAME_BONES = ["w-14", "w-24", "w-11", "w-32", "w-18", "w-28", "w-16"];

/** One row that moves by itself: its chips twice, so the turn has no seam. */
function MarqueeRow({
  row,
  items,
  children,
}: {
  row: number;
  items: number;
  children: (copy: number) => ReactNode;
}) {
  return (
    <div
      className={cn(
        "flex w-max animate-[logo-marquee_60s_linear_infinite] rtl:[--marquee-dir:-1]",
        "group-hover/marquee:[animation-play-state:paused] motion-reduce:animate-none",
      )}
      style={{
        animationDuration: `${items * SECONDS_PER_ITEM}s`,
        animationDirection: row % 2 ? "reverse" : "normal",
      }}
    >
      {[0, 1].map((copy) => (
        <div key={copy} className="flex shrink-0 gap-2 pe-2">
          {children(copy)}
        </div>
      ))}
    </div>
  );
}

/** The rows while the items load: the real chips with bones in them, in the same motion. */
function LogoMarqueeSkeleton() {
  return (
    <div aria-hidden="true" className={cn(FRAME, "flex flex-col gap-2")}>
      {Array.from({ length: ROWS }, (_, row) => (
        <MarqueeRow key={row} row={row} items={MIN_ITEMS}>
          {() =>
            Array.from({ length: MIN_ITEMS }, (_item, index) => (
              <div key={index} className={cn(CHIP, "any-pointer-coarse:min-h-[44px]")}>
                <Bone className="size-5" />
                <Bone
                  className={cn(
                    "h-3.5 rounded-sm",
                    NAME_BONES[(index + row * 2) % NAME_BONES.length],
                  )}
                />
              </div>
            ))
          }
        </MarqueeRow>
      ))}
    </div>
  );
}

/**
 * Rows of logos that move by themselves, each one against the row above it, and stop under
 * the pointer. A click opens the item. The page lists the same items below, so the Tab key
 * skips the moving buttons. Without `onOpen` the rows are decoration that screen readers skip.
 */
export function LogoMarquee<Item extends MarqueeItem>({
  items,
  onOpen,
}: {
  items: Item[];
  onOpen?: (item: Item, from: HTMLElement) => void;
}) {
  if (items.length === 0) return <LogoMarqueeSkeleton />;
  const rows = Array.from({ length: ROWS }, (_, row) =>
    items.length < ROWS ? items : items.filter((_item, index) => index % ROWS === row),
  );
  // The focus comes back to the button that opened the item, and a repeated one is hidden
  // from screen readers. The first button of an item is never a repeated one.
  const open = (item: Item, clicked: HTMLElement) => {
    const buttons = clicked
      .closest("[data-marquee]")
      ?.querySelectorAll<HTMLElement>("[data-marquee-item]");
    const first = [...(buttons ?? [])].find((el) => el.dataset.marqueeItem === item.id);
    onOpen?.(item, first ?? clicked);
  };
  return (
    // Not overflow-hidden: the focus on a button out of view would scroll the rows.
    <div
      data-marquee=""
      aria-hidden={!onOpen || undefined}
      className={cn(
        FRAME,
        "group/marquee flex flex-col gap-2 duration-300 animate-in fade-in motion-reduce:animate-none",
      )}
    >
      {rows.map((own, row) => {
        const turns = Math.ceil(MIN_ITEMS / own.length);
        const turn = Array.from({ length: turns }, () => own).flat();
        return (
          <MarqueeRow key={row} row={row} items={turn.length}>
            {(copy) =>
              turn.map((item, index) => {
                // A list shorter than the rows is the same in each row.
                const repeated =
                  copy > 0 || index >= own.length || (row > 0 && items.length < ROWS);
                const content = (
                  <>
                    <span className="flex size-5 shrink-0 items-center justify-center">
                      {item.logo}
                    </span>
                    <span
                      dir="auto"
                      className="whitespace-nowrap text-sm font-medium text-foreground"
                    >
                      {item.name}
                    </span>
                  </>
                );
                if (!onOpen) {
                  return (
                    <div key={`${index}:${item.id}`} className={CHIP}>
                      {content}
                    </div>
                  );
                }
                return (
                  <button
                    key={`${index}:${item.id}`}
                    type="button"
                    data-marquee-item={item.id}
                    tabIndex={-1}
                    aria-hidden={repeated || undefined}
                    // A repeated button is hidden from screen readers, so it must not take the focus.
                    onMouseDown={repeated ? (event) => event.preventDefault() : undefined}
                    onClick={(event) => open(item, event.currentTarget)}
                    className={cn(
                      CHIP,
                      "cursor-pointer outline-none transition-colors hover:border-foreground/20 hover:bg-accent/55 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring/50",
                    )}
                  >
                    {content}
                  </button>
                );
              })
            }
          </MarqueeRow>
        );
      })}
    </div>
  );
}
