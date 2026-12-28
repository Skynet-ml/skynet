import { Skeleton } from "@/shared/ui/skeleton";
import { Card, CardContent } from "@/shared/ui/primitives/card";
import { cn } from "@/shared/lib/utils";
import { CARD_TOOLBAR_HEIGHT, EMPTY_CARD_STATE } from "../constants";

/** The empty card of the Jobs and Analytics tabs, for a tab that was empty last time. */
export function EmptyCardSkeleton() {
  return (
    <Card className="overflow-hidden border-border/60">
      <CardContent className="px-3 pt-4 sm:px-6 sm:pt-5">
        <div className={cn("mb-3", CARD_TOOLBAR_HEIGHT)} />
        <div className={cn("flex flex-col items-center gap-3 py-16", EMPTY_CARD_STATE)}>
          <Skeleton width={48} height={48} borderRadius={12} containerClassName="leading-none" />
          <Skeleton width={160} height={16} />
          <Skeleton width={240} height={14} containerClassName="max-w-full" />
        </div>
      </CardContent>
    </Card>
  );
}
