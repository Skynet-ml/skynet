"use client";

import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone, TextBone } from "@/shared/ui/skeleton";

/** The compact `EmptyState` with an icon tile as bones, for a list that was empty the last time. */
export function EmptyStateSkeleton({ title, description }: { title: string; description: string }) {
  return (
    <SkeletonStatus>
      <div className="flex flex-col items-center gap-4 px-6 py-12 text-center">
        <Bone className="size-12 rounded-soft" />
        <div className="max-w-[260px] space-y-1.5">
          <p className="text-sm font-medium">
            <TextBone>{title}</TextBone>
          </p>
          <p className="max-w-xs text-xs leading-relaxed">
            <TextBone>{description}</TextBone>
          </p>
        </div>
      </div>
    </SkeletonStatus>
  );
}
