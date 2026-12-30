"use client";

import { createPortal } from "react-dom";
import { motion, AnimatePresence, useReducedMotion } from "motion/react";

import { EvolutionMorph } from "@/shared/ui/evolution-morph";
import { PageCover } from "@/shared/ui/page-cover";
import { SplashFrame } from "@/shared/ui/splash-frame";
import { SplashWordmark } from "@/shared/ui/splash-wordmark";

/**
 * Hold (ms) the splash stays up before routing to the new optimization.
 * Mirrors the manual wizard submit so the agent-driven submit feels identical. The
 * evolution morph plays at the speed that lands it on the human in this time.
 */
export const SUBMIT_SPLASH_HOLD_MS = 2600;
// The letters need 300 ms to settle, so the solid name stands as the splash ends.
const LETTERS_MORPH_MS = SUBMIT_SPLASH_HOLD_MS - 300;

/**
 * Full-screen submit splash: the opening frame of the app over the warm canvas, with the
 * fish-to-human evolution above the morphing name. It plays while an optimization submission
 * settles and the app routes to the new job. Shared by the manual wizard submit (``SubmitSplash``), the
 * agent-panel auto-submit and the end of the setup, so all of them render the identical banner.
 *
 * `slideOut` makes hiding it the mirror of its entrance (the panel slides back
 * up, revealing what is beneath) instead of vanishing with the route change;
 * `onExited` fires once it is gone. Only the end of the setup hides it this way.
 */
export function SubmitSplashOverlay({
  show,
  slideOut = false,
  onExited,
}: {
  show: boolean;
  slideOut?: boolean;
  onExited?: () => void;
}) {
  const reduceMotion = useReducedMotion() ?? false;
  if (typeof document === "undefined") return null;

  return createPortal(
    <AnimatePresence onExitComplete={onExited}>
      {show && (
        <motion.div
          className="fixed inset-0 z-[99999] flex items-center justify-center"
          style={{
            backgroundColor: "var(--surface-3)",
            // Hidden figure lines are masked with this colour, so it must match the backdrop.
            ["--evolution-ground" as string]: "var(--surface-3)",
          }}
          initial={{ y: "-100%" }}
          animate={{ y: 0 }}
          exit={
            slideOut
              ? reduceMotion
                ? { opacity: 0, transition: { duration: 0.2 } }
                : { y: "-100%" }
              : undefined
          }
          transition={{ duration: 0.5, ease: [0.16, 1, 0.3, 1] }}
        >
          <PageCover />
          <SplashFrame
            figure={<EvolutionMorph launch width={300} durationMs={SUBMIT_SPLASH_HOLD_MS} />}
            wordmark={<SplashWordmark morphMs={LETTERS_MORPH_MS} />}
          />
        </motion.div>
      )}
    </AnimatePresence>,
    document.body,
  );
}
