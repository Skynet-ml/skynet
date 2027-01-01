"use client";

import type { ReactNode } from "react";

import { popOutBridge } from "../bridge";
import { useAwayChat } from "../hooks";
import { openPopOut } from "./ChatPopOutItem";
import { PoppedOutNotice } from "./PopOut";

/** The chat's place in the main window: the chat, or the notice while it has its own window. */
export function AwayChat({ children }: { children: ReactNode }) {
  const away = useAwayChat();
  if (away === null) return children;
  return (
    <div className="absolute inset-0 flex">
      <PoppedOutNotice
        onReturn={() => void popOutBridge()?.back(away).catch(() => {})}
        onShow={() => void openPopOut(away)}
      />
    </div>
  );
}
