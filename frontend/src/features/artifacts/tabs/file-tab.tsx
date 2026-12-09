"use client";

import * as React from "react";

import { FileTabsContext } from "@/shared/lib/file-tabs";
import { cn } from "@/shared/lib/utils";
import { fileIcon } from "@/shared/ui/file-icons";

import type { TabProps, TabView } from "./registry";

const baseName = (path: string) => path.slice(path.lastIndexOf("/") + 1);
const parentName = (path: string) => {
  const dir = path.slice(0, Math.max(path.lastIndexOf("/"), 0));
  return dir.slice(dir.lastIndexOf("/") + 1);
};

function FileIconImage({ path }: { path: string }) {
  const icon = fileIcon(baseName(path));
  const cls = "size-3.5 shrink-0";
  if (!icon.lightSrc) return <img src={icon.src} alt="" aria-hidden className={cls} />;
  return (
    <>
      <img src={icon.lightSrc} alt="" aria-hidden className={cn(cls, "dark:hidden")} />
      <img src={icon.src} alt="" aria-hidden className={cn(cls, "hidden dark:block")} />
    </>
  );
}

function FileLabel({ tab }: TabProps) {
  const path = tab.ref ?? "";
  const open = React.useContext(FileTabsContext)?.open ?? [];
  const name = baseName(path);
  // Two open files with one name also show their folders, as VS Code does.
  const twin = open.some((p) => p !== path && baseName(p) === name);
  const parent = twin ? parentName(path) : "";
  return (
    <span className="flex min-w-0 items-center gap-1.5" title={path} dir="ltr">
      <FileIconImage path={path} />
      <span className="truncate">{name}</span>
      {parent && <span className="truncate font-normal text-muted-foreground">{parent}</span>}
    </span>
  );
}

/** A file tab: the Changes pane draws the file's editor, so the tab has no body of its own. */
export const fileTab: TabView = {
  name: ({ tab }) => tab.ref ?? "",
  Label: FileLabel,
  Body: () => null,
};
