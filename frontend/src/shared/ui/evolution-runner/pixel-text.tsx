"use client";

import { useEffect, useRef } from "react";
import { showFace } from "./face";
import { showPixels, type Look } from "./pixel-font";

/** Text in square pixels. A screen reader and a search in the page find the words themselves. */
export function PixelText({ children, look }: { children: string; look: Look }) {
  const svg = useRef<SVGSVGElement>(null);
  useEffect(() => (svg.current ? showPixels(svg.current, children, look) : undefined), [children, look]);
  return (
    <>
      <span className="sr-only">{children}</span>
      <svg
        ref={svg}
        aria-hidden
        width="0"
        height="0"
        shapeRendering="crispEdges"
        className={`block max-w-none overflow-visible ${look === "wide" ? "mx-auto" : ""}`}
      >
        <path fill="currentColor" />
      </svg>
    </>
  );
}

/** The face of the page. Its folded corner is at the end of the line, as on paper. */
export function PixelFace({ glad }: { glad: boolean }) {
  const svg = useRef<SVGSVGElement>(null);
  useEffect(() => (svg.current ? showFace(svg.current, glad) : undefined), [glad]);
  return (
    <svg
      ref={svg}
      aria-hidden
      width="0"
      height="0"
      shapeRendering="crispEdges"
      className="block shrink-0 rtl:-scale-x-100"
    >
      <path fill="currentColor" />
    </svg>
  );
}
