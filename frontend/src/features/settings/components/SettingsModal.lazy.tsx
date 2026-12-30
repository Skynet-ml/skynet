"use client";

import * as React from "react";
import dynamic from "next/dynamic";
import { useSession } from "next-auth/react";
import { msg } from "@/shared/lib/messages";
import { LoadingState } from "@/shared/ui/loading-state";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/shared/ui/primitives/dialog";
import { Bone } from "@/shared/ui/skeleton";
import { useSettingsModal } from "../hooks/use-settings-modal";

const BODY = "h-[calc(100dvh-5.75rem)] max-h-[680px] sm:h-[min(72dvh,680px)]";

/** The settings window with bones, for a click that comes before its code. */
function SettingsModalSkeleton() {
  const { open, setOpen, guided } = useSettingsModal();
  return (
    <Dialog open={open} onOpenChange={setOpen} modal={!guided}>
      <DialogContent
        aria-describedby={undefined}
        // The opener keeps the focus, so the real window gives it back to the opener.
        onOpenAutoFocus={(e) => e.preventDefault()}
        onCloseAutoFocus={(e) => e.preventDefault()}
        onInteractOutside={guided ? (e) => e.preventDefault() : undefined}
        onEscapeKeyDown={guided ? (e) => e.preventDefault() : undefined}
        className="max-h-[calc(100dvh-1rem)] w-[calc(100vw-1rem)] gap-0 overflow-hidden p-0 [--dialog-close-y:1.467rem] sm:max-w-4xl sm:[--dialog-close-y:1.717rem] any-pointer-coarse:[--dialog-close-y:30px]"
      >
        <DialogHeader className="border-b border-border/40 px-4 py-3 pe-12 any-pointer-coarse:h-[60px] any-pointer-coarse:justify-center sm:px-5 sm:py-4">
          <DialogTitle>{msg("settings.title")}</DialogTitle>
        </DialogHeader>
        <LoadingState
          name="settings-window"
          className={BODY}
          skeleton={
            <div className={`flex flex-col md:flex-row ${BODY}`}>
              <div className="flex shrink-0 flex-col gap-3 border-b border-border/40 p-3 md:w-[220px] md:border-b-0 md:border-e">
                <Bone className="h-8 w-full" />
                {["w-3/5", "w-1/2", "w-2/3", "w-2/5", "w-3/5", "w-1/2", "w-2/3"].map(
                  (width, index) => (
                    <Bone
                      key={index}
                      className={`mx-3 my-1 h-4 ${width} ${index > 0 ? "max-md:hidden" : ""}`}
                    />
                  ),
                )}
              </div>
              <div className="flex min-w-0 flex-1 flex-col gap-6 px-4 py-4 md:px-6 md:py-5">
                <Bone className="h-5 w-32" />
                {Array.from({ length: 5 }, (_, index) => (
                  <div key={index} className="flex items-center justify-between gap-3">
                    <div className="flex flex-1 flex-col gap-1.5">
                      <Bone className="h-3.5 w-1/3" />
                      <Bone className="h-3 w-3/5" />
                    </div>
                    <Bone className="h-8 w-20" />
                  </div>
                ))}
              </div>
            </div>
          }
        />
      </DialogContent>
    </Dialog>
  );
}

// The settings modal (1300+ lines, Recharts via UsageTab, @lobehub/icons via
// ByokKeysSection) never renders on first paint — the dialog starts closed —
// yet the always-mounted root layout pulls its entire static import graph
// into the shared first-load chunk on every route. Re-export it lazily so the
// chunk fetches post-hydration, off the first-paint critical path. Kept in a
// dedicated "use client" module because `ssr: false` is only valid in Client
// Components.
const LazySettingsModal = dynamic(() => import("./SettingsModal").then((m) => m.SettingsModal), {
  ssr: false,
  loading: SettingsModalSkeleton,
});

// Idle-time warm-up bound: the dashboard's first data fetches have settled by
// then on any machine, so the modal chunk group stops competing with them.
const WARM_IDLE_TIMEOUT_MS = 3000;
// Browsers without requestIdleCallback (Safari) warm this long after `load`.
const WARM_FALLBACK_MS = 1500;

/**
 * Mount the lazy settings modal once it is needed, or once the page of a
 * signed-in user has gone idle after loading — whichever comes first.
 *
 * Merely rendering the `dynamic()` component starts its chunk fetch, and that
 * group (settings, billing, the wallet charts, the provider icon set) is the
 * heaviest thing on a page load after the app itself. Holding it back until
 * idle keeps it off the same connection budget as the dashboard's first data
 * fetches; an explicit open still mounts it immediately, and once mounted it
 * stays mounted so close animations behave as before. A signed-out visitor has
 * no button that opens it, so the group waits there until the sign-in.
 */
export function SettingsModal() {
  const { open } = useSettingsModal();
  const signedIn = useSession().status === "authenticated";
  const [warm, setWarm] = React.useState(false);

  React.useEffect(() => {
    if (warm) return;
    if (open) {
      setWarm(true);
      return;
    }
    if (!signedIn) return;
    let idleId: number | undefined;
    let timer: number | undefined;
    const schedule = () => {
      if (typeof window.requestIdleCallback === "function") {
        idleId = window.requestIdleCallback(() => setWarm(true), { timeout: WARM_IDLE_TIMEOUT_MS });
      } else {
        timer = window.setTimeout(() => setWarm(true), WARM_FALLBACK_MS);
      }
    };
    if (document.readyState === "complete") schedule();
    else window.addEventListener("load", schedule, { once: true });
    return () => {
      window.removeEventListener("load", schedule);
      if (idleId !== undefined) window.cancelIdleCallback(idleId);
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [open, warm, signedIn]);

  return warm ? <LazySettingsModal /> : null;
}
