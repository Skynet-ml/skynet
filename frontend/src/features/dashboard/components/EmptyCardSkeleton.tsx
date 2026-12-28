import { Skeleton, TextBone } from "@/shared/ui/skeleton";
import { Card, CardContent } from "@/shared/ui/primitives/card";
import { cn } from "@/shared/lib/utils";
import { CARD_TOOLBAR_HEIGHT, EMPTY_CARD_STATE } from "../constants";

/** The empty card of the Jobs and Analytics tabs, for a tab that was empty last time. */
export function EmptyCardSkeleton({ title, description }: { title: string; description: string }) {
  return (
    <Card className="overflow-hidden border-border/60">
      <CardContent className="px-3 pt-4 sm:px-6 sm:pt-5">
        <div className={cn("mb-3", CARD_TOOLBAR_HEIGHT)} />
        <div className={cn("flex flex-col items-center gap-3 py-16", EMPTY_CARD_STATE)}>
          <Skeleton width={48} height={48} borderRadius={16} containerClassName="leading-none" />
          <div className="space-y-1 text-center">
            <p className="text-base font-medium">
              <TextBone>{title}</TextBone>
            </p>
            <p className="max-w-xs text-sm">
              <TextBone>{description}</TextBone>
            </p>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
