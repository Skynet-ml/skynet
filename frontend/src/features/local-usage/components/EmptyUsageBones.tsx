"use client";

import { Bone, TextBone } from "@/shared/ui/skeleton";

/** The page `EmptyState` with an icon tile as bones, for usage that was empty the last time. */
export function EmptyUsageBones({ title, description }: { title: string; description: string }) {
  return (
    <div aria-hidden="true" className="flex flex-col items-center gap-3 py-16 text-center">
      <Bone className="size-12 rounded-soft" />
      <div className="space-y-1">
        <p className="text-base font-medium">
          <TextBone>{title}</TextBone>
        </p>
        <p className="max-w-xs text-sm">
          <TextBone>{description}</TextBone>
        </p>
      </div>
    </div>
  );
}
