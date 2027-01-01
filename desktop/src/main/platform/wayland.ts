/**
 * Whether this is a Wayland session. T3 Code takes no picture under X11: its
 * own screen says that it needs Wayland. The preload script loads this file,
 * so it must import nothing.
 */
export function isWayland(env: NodeJS.ProcessEnv = process.env): boolean {
  return Boolean(env.WAYLAND_DISPLAY) || env.XDG_SESSION_TYPE?.toLowerCase() === "wayland";
}
