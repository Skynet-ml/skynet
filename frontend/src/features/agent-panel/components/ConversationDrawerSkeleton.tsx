"use client";

import { screenRows } from "@/shared/lib/layout-hint";
import { IconBone, Skeleton } from "@/shared/ui/skeleton";

/** The chat list as it last showed: its heading kind, and the rows open under each heading. */
export interface ChatListShape {
  /** "group" is a folder, status or place heading, "date" a day label, "none" no heading. */
  heading: "group" | "date" | "none";
  groups: number[];
}

const COLD_SHAPE: ChatListShape = { heading: "date", groups: [5] };
const TITLE_WIDTHS = ["90%", "75%", "82%", "68%", "85%"];
const ROW_PX = 34;

/** The shape cut to one screen; a heading takes the place of a row, also over a closed group. */
function fitScreen({ heading, groups }: ChatListShape): number[] {
  const out: number[] = [];
  let left = screenRows(ROW_PX);
  for (const rows of groups) {
    if (heading !== "none") left -= 1;
    if (left < 0) break;
    const take = Math.min(rows, left);
    out.push(take);
    left -= take;
  }
  return out;
}

// The bones keep the real rows' heights (SIDEBAR_ROW_CLASS and the group
// headings), so nothing jumps when the chats land.
export function ConversationDrawerSkeleton({ shape = COLD_SHAPE }: { shape?: ChatListShape }) {
  return (
    <div aria-hidden="true">
      {fitScreen(shape).map((rows, g) => (
        <div
          key={g}
          className={shape.heading === "group" ? "mt-5 first:mt-2" : "mt-2 first:mt-0"}
        >
          {shape.heading === "group" && (
            <div className="mb-1 flex h-10 items-center gap-1.5 ps-2.5 pe-1 text-[1.3125rem]">
              <Skeleton width={24} height={24} borderRadius={0} />
              <Skeleton width={156} height={20} />
            </div>
          )}
          {shape.heading === "date" && (
            <div className="flex items-center gap-1.5 px-2 py-1.5 text-[0.9375rem]">
              <IconBone className="size-3" />
              <Skeleton width={64} />
            </div>
          )}
          {Array.from({ length: rows }, (_, r) => (
            <div
              key={r}
              className="flex min-h-[44px] items-center py-1.5 ps-2.5 pe-3.5 lg:mb-0.5 lg:min-h-10 any-pointer-coarse:min-h-[44px] any-pointer-coarse:pe-12"
            >
              <Skeleton
                width={TITLE_WIDTHS[r % TITLE_WIDTHS.length]}
                height={20}
                containerClassName="flex-1 leading-none"
              />
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}
