"use client";

import { useIsMac } from "@/shared/hooks/use-is-mac";
import { Kbd } from "@/shared/ui/kbd";
import { keyCaps } from "../shortcut";

export function ShortcutKeys({ shortcut }: { shortcut: string }) {
  const mac = useIsMac();
  return (
    <span dir="ltr" className="inline-flex shrink-0 items-center gap-1">
      {keyCaps(shortcut, mac).map((cap, n) => (
        <Kbd key={n} className="h-6 min-w-6 text-sm text-foreground">
          {cap}
        </Kbd>
      ))}
    </span>
  );
}
