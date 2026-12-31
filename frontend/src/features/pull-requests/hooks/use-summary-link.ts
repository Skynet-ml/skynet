import * as React from "react";

import type { PullTarget } from "@/shared/lib/pull-links";

/** The name that GitHub gives to a heading: its words with a line between them. */
const headingName = (heading: Element) =>
  (heading.textContent ?? "")
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{M}\p{N}\s_-]/gu, "")
    .replace(/\s/g, "-");

/** The part of the description that an anchor names. The second heading with one name ends with "-1". */
function findPart(description: Element, anchor: string): Element | undefined {
  const name = anchor.replace(/^user-content-/, "");
  const marked = [...description.querySelectorAll("[id]")].find(({ id }) =>
    [name, `user-content-${name}`].includes(id),
  );
  if (marked) return marked;
  const used = new Map<string, number>();
  return [...description.querySelectorAll("h1,h2,h3,h4,h5,h6")].find((heading) => {
    const own = headingName(heading);
    const n = used.get(own) ?? 0;
    used.set(own, n + 1);
    return (n ? `${own}-${n}` : own) === name.toLowerCase();
  });
}

/** Scrolls the Summary tab to the checks or to the part of the description that a link names. */
export function useSummaryLink(target: PullTarget | null) {
  const root = React.useRef<HTMLDivElement>(null);
  const checks = React.useRef<HTMLDivElement>(null);
  const description = React.useRef<HTMLElement>(null);
  React.useEffect(() => {
    if (target?.kind === "checks") return checks.current?.scrollIntoView({ block: "start" });
    if (target?.kind !== "summary") return;
    if (target.anchor === "top") return root.current?.scrollTo({ top: 0 });
    const place = description.current;
    if (!place) return;
    if (/^issue-\d+$/.test(target.anchor)) return place.scrollIntoView({ block: "start" });
    const go = () => {
      const part = findPart(place, target.anchor);
      part?.scrollIntoView({ block: "start" });
      return Boolean(part);
    };
    if (go()) return;
    // The description comes on screen a moment after its tab.
    const watch = new MutationObserver(() => go() && watch.disconnect());
    watch.observe(place, { childList: true, subtree: true });
    return () => watch.disconnect();
  }, [target]);
  return { root, checks, description };
}
