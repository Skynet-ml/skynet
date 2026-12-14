import { createContext, useContext, useState, type ReactNode } from "react";

const FrameLayer = createContext<HTMLElement | null>(null);

/**
 * The node beside the frame's card, for a fixed overlay such as a drawer. The
 * card's backdrop blur makes it the containing block of a fixed child, so the
 * overlay goes here. The node stays inside the wizard, so the wizard's inert and
 * hidden states still reach it. Null outside a frame.
 */
export function useStepFrameLayer() {
  return useContext(FrameLayer);
}

/**
 * The frame every setup step shares: a card with the step's question in a
 * title bar and a scrolling body below it.
 */
export function StepFrame({ title, children }: { title: string; children: ReactNode }) {
  const [layer, setLayer] = useState<HTMLElement | null>(null);
  return (
    <>
      <div className="flex h-full min-h-0 flex-col overflow-hidden rounded-2xl border border-border/50 bg-card/80 backdrop-blur-xl">
        <div className="shrink-0 border-b border-border/30 px-4 py-3 sm:px-6">
          <h3 className="text-lg font-semibold tracking-tight text-foreground">{title}</h3>
        </div>
        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
          <FrameLayer.Provider value={layer}>{children}</FrameLayer.Provider>
        </div>
      </div>
      <div ref={setLayer} />
    </>
  );
}
