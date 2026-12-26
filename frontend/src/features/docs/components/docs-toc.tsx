"use client";

import * as React from "react";
import { cn } from "@/shared/lib/utils";
import { useIndicator } from "../lib/use-indicator";

interface TocHeading {
  depth: 2 | 3;
  text: string;
  id: string;
}

/** The "On this page" list. It marks the section at the top of the screen. */
export function DocsToc({ headings, title }: { headings: TocHeading[]; title: string }) {
  const [current, setCurrent] = React.useState<string | null>(headings[0]?.id ?? null);
  const { ref: indicatorRef, box, moved } = useIndicator<HTMLUListElement>(current);

  React.useEffect(() => {
    const elements = headings
      .map((h) => document.getElementById(h.id))
      .filter((el): el is HTMLElement => el !== null);
    if (!elements.length) return;
    const update = () => {
      // The last heading above a line near the top of the screen is current.
      let id = elements[0]?.id ?? null;
      for (const el of elements) {
        if (el.getBoundingClientRect().top <= 120) id = el.id;
        else break;
      }
      // Short last sections cannot reach that line, so the end of the page marks the last one.
      const root = document.documentElement;
      if (window.scrollY > 0 && window.scrollY + window.innerHeight >= root.scrollHeight - 2) {
        id = elements[elements.length - 1]?.id ?? id;
      }
      setCurrent(id);
    };
    update();
    window.addEventListener("scroll", update, { passive: true });
    return () => window.removeEventListener("scroll", update);
  }, [headings]);

  if (!headings.length) return null;
  return (
    <nav aria-label={title} className="text-sm">
      <p className="mb-3 font-medium text-foreground">{title}</p>
      <ul ref={indicatorRef} className="relative space-y-2 border-s border-border">
        {/* One marker slides between sections, so the reader sees where they moved. */}
        {box && (
          <span
            aria-hidden="true"
            className={cn(
              "pointer-events-none absolute -start-px top-0 w-0.5 rounded-full bg-primary",
              moved && "docs-indicator",
            )}
            style={{
              height: box.height,
              transform: `translateY(${box.y}px)`,
            }}
          />
        )}
        {headings.map((h) => (
          <li key={h.id}>
            <a
              href={`#${h.id}`}
              aria-current={current === h.id ? "location" : undefined}
              data-active={current === h.id}
              className={cn(
                "-ms-px block border-s-2 border-transparent py-0.5 leading-snug transition-colors duration-200",
                h.depth === 3 ? "ps-6" : "ps-3",
                current === h.id
                  ? "text-foreground"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {h.text}
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}
