import * as React from "react";
import { pressesCommand } from "@/shared/lib/key-rules";
import { reachesControl } from "@/shared/ui/agent/composer-keys";

/**
 * The keys of the message box's model and effort menu and branch picker. They have no fixed key:
 * without the engine's key rules they do nothing.
 *
 * Args:
 *   levels: The effort levels of the chosen model, from weak to strong.
 *   current: The level that runs now.
 *   onLevel: Runs the picked level.
 *   openEffort: Opens the menu on its effort slider.
 *   toggleModels: Opens the menu on its models, or closes it.
 *
 * Returns:
 *   The refs of the elements that hold the menu's button and the branch button.
 */
export function useComposerKeys(keys: {
  levels: readonly string[];
  current: string | undefined;
  onLevel: (level: string) => void;
  openEffort: () => void;
  toggleModels: () => void;
}) {
  const effortRef = React.useRef<HTMLSpanElement>(null);
  const branchRef = React.useRef<HTMLSpanElement>(null);
  const latest = React.useRef(keys);
  React.useEffect(() => {
    latest.current = keys;
  });
  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const { levels, current, onLevel, openEffort, toggleModels } = latest.current;
      const button = (ref: React.RefObject<HTMLElement | null>) => ref.current?.querySelector("button") ?? null;
      if (pressesCommand(e, "composer.branch", false)) {
        const branch = button(branchRef);
        if (!reachesControl(e, branch)) return;
        e.preventDefault();
        branch!.click();
        return;
      }
      if (pressesCommand(e, "modelPicker.toggle", false)) {
        const menu = button(effortRef);
        // The open menu hides the rest of the page, and its own button with it.
        const isOpen = menu?.getAttribute("aria-expanded") === "true" && !e.repeat;
        if (!isOpen && !reachesControl(e, menu)) return;
        e.preventDefault();
        toggleModels();
        return;
      }
      const opens = pressesCommand(e, "composer.effort", false);
      const step = pressesCommand(e, "composer.increaseEffort", false)
        ? 1
        : pressesCommand(e, "composer.decreaseEffort", false)
          ? -1
          : 0;
      if ((!opens && !step) || !levels.length || !reachesControl(e, button(effortRef))) return;
      e.preventDefault();
      if (opens) {
        openEffort();
        return;
      }
      const next = levels[Math.max(0, levels.indexOf(current ?? "")) + step];
      if (next !== undefined) onLevel(next);
    };
    // Before the editor: outside a Mac, Ctrl+Shift+. is its quote key too, and the user's rule wins.
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);
  return { effortRef, branchRef };
}
