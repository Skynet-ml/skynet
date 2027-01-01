"use client";

/** The bones of a component view while its rows load: the spec is known, so each part keeps its place. */

import { cn } from "@/shared/lib/utils";
import { Bone } from "@/shared/ui/skeleton";

import type { LabelControl, ViewNode } from "./schema";

const TABLE_ROWS = 6;
// A dataset's columns are not known yet, so a part that shows all of them draws this many.
const COLUMNS = 3;

/** The bones of one label control: its name, then its choices or its field. */
function ControlBones({ control }: { control: LabelControl }) {
  const choices =
    control.control === "yes_no"
      ? 2
      : control.control === "single" || control.control === "multi"
        ? (control.options?.length ?? 0)
        : 0;
  return (
    <div className="flex flex-col gap-1.5">
      <Bone className="h-3 w-20" />
      {choices > 0 ? (
        <div className="flex flex-wrap gap-1.5">
          {Array.from({ length: choices }, (_, i) => (
            <Bone key={i} className="h-7 w-16" />
          ))}
        </div>
      ) : (
        <Bone className="h-8 w-full" />
      )}
    </div>
  );
}

function NodeBones({ node }: { node: ViewNode }) {
  switch (node.type) {
    case "group":
      return (
        <div
          className={cn(
            "flex min-w-0 flex-col gap-3",
            node.direction === "row" && "@2xl:flex-row @2xl:items-start [&>*]:min-w-0 [&>*]:flex-1",
          )}
        >
          <ViewBones nodes={node.children} />
        </div>
      );
    case "row_viewer":
      return (
        <div className="flex flex-col gap-3 rounded-lg border p-3">
          {Array.from({ length: node.fields?.length ?? COLUMNS }, (_, i) => (
            <div key={i} className="flex flex-col gap-1">
              <Bone className="h-3 w-20" />
              <Bone className="h-4 w-4/5" />
            </div>
          ))}
        </div>
      );
    case "label_controls":
      return (
        <div className="flex flex-col gap-3 rounded-lg border p-3">
          {node.controls.map((control) => (
            <ControlBones key={control.column} control={control} />
          ))}
          <div className="flex items-center justify-between gap-2">
            <Bone className="h-7 w-20" />
            <Bone className="h-7 w-20" />
            <Bone className="h-7 w-20" />
          </div>
        </div>
      );
    case "progress":
      return (
        <div className="flex flex-col gap-1.5">
          <Bone className="h-3 w-24" />
          <Bone className="h-2 w-full" />
        </div>
      );
    case "filter_bar":
      return <Bone className="h-8 w-full" />;
    case "data_table":
      return (
        <div className="rounded-lg border">
          {Array.from({ length: Math.min(node.page_size, TABLE_ROWS) + 1 }, (_, row) => (
            <div key={row} className={cn("flex gap-4 px-2 py-2", row > 0 && "border-t")}>
              {Array.from({ length: node.columns?.length ?? COLUMNS }, (_, i) => (
                <div key={i} className="min-w-0 flex-1">
                  <Bone className="h-3.5 w-3/5" />
                </div>
              ))}
            </div>
          ))}
        </div>
      );
    case "ai_help":
      return (
        <div className="flex items-center justify-between gap-2 rounded-lg border p-3">
          <Bone className="h-4 w-20" />
          <Bone className="h-6 w-24" />
        </div>
      );
    case "judge":
      return (
        <div className="flex flex-col gap-2 rounded-lg border p-3">
          <Bone className="h-4 w-20" />
          <Bone className="h-3 w-28" />
          <Bone className="h-24 w-full" />
          <Bone className="h-6 w-28" />
        </div>
      );
  }
}

/**
 * Show the bones of a view's parts, in the view's own layout.
 *
 * Args:
 *   nodes: The view's parts.
 */
export function ViewBones({ nodes }: { nodes: readonly ViewNode[] }) {
  return (
    <>
      {nodes.map((node, i) => (
        <NodeBones key={i} node={node} />
      ))}
    </>
  );
}
