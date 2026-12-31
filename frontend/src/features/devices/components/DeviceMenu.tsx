"use client";

import type { DeviceFold } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import {
  AppWindow,
  ArrowCounterClockwise,
  Check,
  Cube,
  DeviceMobile,
  DotsThree,
  Keyboard,
  Moon,
  Rows,
  Sun,
  TextAa,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";

import type { DeviceControls } from "../hooks/use-device-controls";
import { TEXT_SIZES, textSizeName } from "./DeviceTools";

/** How a phone with a hinge stands. The last two stand on the table. */
export type FoldPosition = "closed" | "book" | "open" | "laptop" | "tent";

export interface DeviceHinge {
  /** From 0 (closed) to 180 (flat). */
  readonly angle: number;
  readonly stand: "laptop" | "tent" | null;
}

/** Names itself at render time, as the texts follow the language. */
const positions = (): Array<[FoldPosition, string]> => [
  ["closed", msg("devices.position.closed")],
  ["book", msg("devices.position.book")],
  ["open", msg("devices.position.open")],
  ["laptop", msg("devices.position.laptop")],
  ["tent", msg("devices.position.tent")],
];

/** The named position of a hinge, or null between two of them. */
function positionOf({ angle, stand }: DeviceHinge): FoldPosition | null {
  if (stand) return stand;
  return angle === 0 ? "closed" : angle === 90 ? "book" : angle === 180 ? "open" : null;
}

export interface DeviceMenuProps {
  /** Null for a device whose settings the app cannot change. */
  controls: DeviceControls | null;
  view3d: boolean;
  onView3d: (on: boolean) => void;
  onRestoreView: () => void;
  /** Whether the keyboard is on the tablet, or null for a device that takes none now. */
  keyboard: boolean | null;
  onKeyboard: (attached: boolean) => void;
  /** Null for a phone that does not fold. */
  fold: DeviceFold | null;
  folding: boolean;
  onFold: (closed: boolean) => void;
  /** Absent for a simulator without a hinge. */
  hinge?: DeviceHinge | null;
  onPosition?: (position: FoldPosition) => void;
  onFloat: () => void;
  disabled: boolean;
}

/** The actions of an open device that have no button of their own. */
export function DeviceMenu({
  controls,
  view3d,
  onView3d,
  onRestoreView,
  keyboard,
  onKeyboard,
  fold,
  folding,
  onFold,
  hinge = null,
  onPosition,
  onFloat,
  disabled,
}: DeviceMenuProps) {
  const settings = controls?.detail?.settings;
  const dark = settings?.appearance === "dark";
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon-xs" aria-label={msg("devices.more")} disabled={disabled} className="shrink-0">
          <DotsThree aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {controls && (
          <>
            <DropdownMenuItem
              disabled={controls.busy || settings?.appearance === undefined}
              onSelect={() => void controls.act({ type: "setAppearance", value: dark ? "light" : "dark" })}
            >
              {dark ? <Sun aria-hidden="true" /> : <Moon aria-hidden="true" />}
              {msg(dark ? "devices.use_light" : "devices.use_dark")}
            </DropdownMenuItem>
            <DropdownMenuSub>
              <DropdownMenuSubTrigger disabled={controls.busy || settings?.textSize === undefined}>
                <TextAa aria-hidden="true" />
                {msg("devices.text_size")}
              </DropdownMenuSubTrigger>
              <DropdownMenuSubContent>
                {TEXT_SIZES.map((value) => (
                  <DropdownMenuItem key={value} onSelect={() => void controls.act({ type: "setTextSize", value })}>
                    <Check className={settings?.textSize === value ? undefined : "invisible"} aria-hidden="true" />
                    {textSizeName(value)}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuSubContent>
            </DropdownMenuSub>
            <DropdownMenuSeparator />
          </>
        )}
        <DropdownMenuItem onSelect={() => onView3d(!view3d)}>
          {view3d ? <DeviceMobile aria-hidden="true" /> : <Cube aria-hidden="true" />}
          {msg(view3d ? "devices.view_flat" : "devices.view_3d")}
        </DropdownMenuItem>
        {view3d && (
          <DropdownMenuItem onSelect={onRestoreView}>
            <ArrowCounterClockwise aria-hidden="true" />
            {msg("devices.view_restore")}
          </DropdownMenuItem>
        )}
        {keyboard !== null && (
          <DropdownMenuItem onSelect={() => onKeyboard(!keyboard)}>
            <Keyboard aria-hidden="true" />
            {msg(keyboard ? "devices.keyboard_detach" : "devices.keyboard_attach")}
          </DropdownMenuItem>
        )}
        {fold && (
          <DropdownMenuItem disabled={folding} onSelect={() => onFold(!fold.closed)}>
            <Rows className="rotate-90" aria-hidden="true" />
            {msg(fold.closed ? "devices.unfold" : "devices.fold")}
          </DropdownMenuItem>
        )}
        {hinge && onPosition && (
          <DropdownMenuSub>
            <DropdownMenuSubTrigger>
              <Rows className="rotate-90" aria-hidden="true" />
              {msg("devices.position")}
            </DropdownMenuSubTrigger>
            <DropdownMenuSubContent>
              {positions().map(([position, name]) => (
                <DropdownMenuItem
                  key={position}
                  aria-current={positionOf(hinge) === position || undefined}
                  onSelect={() => onPosition(position)}
                >
                  <Check
                    className={positionOf(hinge) === position ? undefined : "invisible"}
                    aria-hidden="true"
                  />
                  {name}
                </DropdownMenuItem>
              ))}
            </DropdownMenuSubContent>
          </DropdownMenuSub>
        )}
        <DropdownMenuItem onSelect={onFloat}>
          <AppWindow aria-hidden="true" />
          {msg("devices.float")}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
