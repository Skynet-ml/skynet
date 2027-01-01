/**
 * Build the `before-quit` handler. The first quit request hides the app, then
 * starts `shutdown`. Every request is held with preventDefault, including a
 * second Cmd+Q or a Dock Quit while the stack stops: a request that is not held
 * lets Electron exit at once and leaves Postgres, job VMs and
 * `stack.pids` behind. `shutdown` must end with `app.exit`, which does not emit
 * `before-quit`.
 *
 * `hide` runs first, so the window and the Dock icon go away at once and the
 * stack stops out of sight.
 *
 * `stay` answers first: true means that the app only left the screen and goes
 * on working, so nothing stops and a later quit asks again.
 */
export function holdQuitUntilStopped(
  shutdown: () => void,
  hide: () => void = () => {},
  stay: () => boolean = () => false,
): (event: { preventDefault(): void }) => void {
  let started = false;
  return (event) => {
    event.preventDefault();
    if (started || stay()) return;
    started = true;
    hide();
    shutdown();
  };
}

export interface StackStops {
  frontend(): Promise<void>;
  api(): Promise<void>;
  postgres(): Promise<void>;
  sandboxes(): Promise<void>;
}

/**
 * Stop the web server and the API together, then Postgres and the sandbox
 * VMs together. The API gets its signal first: when the web server ends, the
 * API's open connections break, and a chat then looks like it lost only its
 * connection. Postgres waits for the API: the API's graceful stop can
 * still write job state to the database.
 */
export async function stopServices(stops: StackStops): Promise<void> {
  await Promise.all([stops.api(), stops.frontend()]);
  await Promise.all([stops.postgres(), stops.sandboxes()]);
}
