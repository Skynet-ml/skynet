import type { MenuItemConstructorOptions } from "electron";

/**
 * The app-menu way back from the user's own interface. It is here, outside
 * every page, because a custom page can hide or break all that it shows.
 */
let wayBack: (() => void) | null = null;
let listener: () => void = () => {};

/** Show the menu item with this action, or remove it with null. */
export function setWayBack(run: (() => void) | null): void {
  wayBack = run;
  listener();
}

/** Call the listener when the menu must be built again. */
export function onWayBackChange(changed: () => void): void {
  listener = changed;
}

/** The menu items for the present state: none while no custom interface is saved. */
export function wayBackItems(): MenuItemConstructorOptions[] {
  return wayBack ? [{ label: "Use the Skynet Interface", click: wayBack }, { type: "separator" }] : [];
}
