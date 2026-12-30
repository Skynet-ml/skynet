"use client";

import type { CSSProperties } from "react";
import dynamic from "next/dynamic";
import type { CodeEditorProps } from "./code-editor";
import { Bone, IconButtonBone } from "./skeleton";

/** Widths of the code-line bones. A taller editor stays empty below them, as with short code. */
const LINE_WIDTHS = ["w-[38%]", "w-[56%]", "w-[44%]", "w-[62%]", "w-[30%]", "w-[50%]"];

const Editor = dynamic(() => import("./code-editor").then((module) => module.CodeEditor), {
  ssr: false,
  loading: () => (
    <div aria-hidden="true" className="overflow-hidden rounded-xl border border-border/60">
      <div className="border-b border-border/60 bg-muted px-3 py-1.5">
        <IconButtonBone />
      </div>
      <div style={{ height: "var(--editor-loading-height)" }} className="overflow-hidden bg-background">
        {LINE_WIDTHS.map((width, index) => (
          <div key={index} className="flex h-5 items-center gap-4 px-3 first:mt-2">
            <Bone className="h-3 w-4" />
            <Bone className={`h-3 ${width}`} />
          </div>
        ))}
      </div>
    </div>
  ),
});

/** Reserve the editor's geometry while its client bundle loads. */
export function LazyCodeEditor({ height = "200px", ...props }: CodeEditorProps) {
  return (
    <div
      className="min-w-0"
      style={
        {
          "--editor-loading-height": props.readOnly ? height : `min(${height}, calc(60svh - 4rem))`,
        } as CSSProperties
      }
    >
      <Editor {...props} height={height} />
    </div>
  );
}
