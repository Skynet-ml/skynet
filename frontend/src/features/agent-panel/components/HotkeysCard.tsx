"use client";

import * as React from "react";
import { motion, useReducedMotion } from "motion/react";

import { Keyboard, X } from "@/shared/ui/icons";
import { isMac } from "@/shared/hooks/use-is-mac";
import { useDevicePrefs, type DevicePrefs } from "@/shared/lib/device-prefs";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { Button } from "@/shared/ui/primitives/button";

const EASE = [0.16, 1, 0.3, 1] as const;

/** The keys of each shortcut the chat has now, with the message key of what it does. */
function shortcuts(
  mod: string,
  { sendKey, followUp }: Pick<DevicePrefs, "sendKey" | "followUp">,
): Array<[string[], MessageKey]> {
  // With Enter as the send key, Cmd/Ctrl+Enter does what Enter does not do while a reply runs.
  const steerKeys = sendKey === "enter" && followUp === "steer" ? ["Enter"] : [mod, "Enter"];
  const steers = sendKey === "enter" || followUp === "steer";
  return [
    [[mod, "K"], "agent.hotkeys.search"],
    [["/"], "agent.hotkeys.commands"],
    [sendKey === "enter" ? ["Enter"] : [mod, "Enter"], "agent.hotkeys.send"],
    [sendKey === "enter" ? ["Shift", "Enter"] : ["Enter"], "agent.hotkeys.newline"],
    ...(steers ? [[steerKeys, "agent.hotkeys.steer"] as [string[], MessageKey]] : []),
    [["Tab"], "agent.hotkeys.queue"],
    [[mod, "Shift", "Enter"], "agent.hotkeys.send_now"],
    [[mod, "Alt", "Enter"], "agent.hotkeys.send_new"],
    [[mod, "Alt", "Shift", "Enter"], "agent.hotkeys.send_next"],
    [["↑", "↓"], "agent.hotkeys.history"],
    [[mod, "S"], "agent.hotkeys.stash"],
    [[mod, "Shift", "D"], "agent.hotkeys.dictate"],
    [[mod, "Shift", "A"], "agent.hotkeys.mode"],
    [["1–9"], "agent.hotkeys.answer"],
    // A browser opens a window with Cmd+N.
    [window.skynetDesktop ? [mod, "N"] : [mod, "Shift", "O"], "agent.hotkeys.new_chat"],
    [[mod, "Shift", "["], "agent.hotkeys.previous_chat"],
    [[mod, "Shift", "]"], "agent.hotkeys.next_chat"],
    // A browser owns these keys for its tabs.
    ...(window.skynetDesktop
      ? ([
          [[mod, "1–9"], "agent.hotkeys.jump_chat"],
          [["Ctrl", "Tab"], "agent.hotkeys.recent_chats"],
          [["F6"], "agent.hotkeys.next_area"],
          [["Shift", "F6"], "agent.hotkeys.previous_area"],
          [[mod, "Shift", "T"], "agent.hotkeys.reopen_tab"],
        ] as Array<[string[], MessageKey]>)
      : []),
    [[mod, "Shift", "P"], "agent.hotkeys.pin_chat"],
    [[mod, "Shift", "U"], "agent.hotkeys.unread_chat"],
    [[mod, "B"], "agent.hotkeys.sidebar"],
    [["Esc"], "agent.hotkeys.close"],
  ];
}

/** The `/hotkeys` card: the chat's keyboard shortcuts, in the place of the `/session` card. */
export function HotkeysCard({ onClose }: { onClose: () => void }) {
  const reduce = useReducedMotion();
  const prefs = useDevicePrefs();
  const ref = React.useRef<HTMLElement>(null);
  // As the /session card: focus moves to the card, and back to the opener on close.
  React.useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const card = ref.current;
    card?.focus();
    return () => {
      const active = document.activeElement;
      const lost = !active || active === document.body || Boolean(card?.contains(active));
      if (lost && opener?.isConnected && opener !== card) opener.focus();
    };
  }, []);
  const mod = isMac() ? "⌘" : "Ctrl";
  return (
    <motion.section
      ref={ref}
      tabIndex={-1}
      aria-label={msg("agent.hotkeys.title")}
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        e.stopPropagation();
        onClose();
      }}
      initial={{ opacity: 0, y: reduce ? 0 : 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.28, ease: EASE }}
      className="rounded-md border border-border bg-card px-4 py-3 text-sm focus:outline-none"
    >
      <div className="mb-2 flex items-center gap-2">
        <Keyboard aria-hidden className="size-4 text-muted-foreground" />
        <h3 className="flex-1 text-sm! font-medium! text-foreground">{msg("agent.hotkeys.title")}</h3>
        <Button
          variant="ghost"
          size="icon-xs"
          onClick={onClose}
          aria-label={msg("shared.dialog.close")}
        >
          <X className="size-3.5" />
        </Button>
      </div>
      <dl className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1.5">
        {shortcuts(mod, prefs).map(([keys, label]) => (
          <div key={label} className="contents">
            <dt className="text-muted-foreground">{msg(label)}</dt>
            {/* Keys read left to right in RTL too. */}
            <dd dir="ltr" className="flex justify-end gap-1">
              {keys.map((k) => (
                <kbd
                  key={k}
                  className="rounded border border-border bg-muted px-1.5 font-sans text-xs text-foreground"
                >
                  {k}
                </kbd>
              ))}
            </dd>
          </div>
        ))}
      </dl>
    </motion.section>
  );
}
