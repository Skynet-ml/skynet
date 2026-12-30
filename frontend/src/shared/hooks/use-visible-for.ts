import { useContext, useEffect, useState } from "react";

import { OnPageCover, onPageVisibility, pageHidden } from "@/shared/lib/page-visible";

/** True after the user could see this component for `ms`. A hidden window or a covered page does not count. */
export function useVisibleFor(ms: number): boolean {
  const onCover = useContext(OnPageCover);
  const [reached, setReached] = useState(ms <= 0);

  useEffect(() => {
    if (reached) return;
    let left = ms;
    let since = 0;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const stop = () => {
      if (timer === null) return;
      clearTimeout(timer);
      timer = null;
      left -= performance.now() - since;
    };
    const follow = () => {
      stop();
      if (pageHidden(onCover)) return;
      since = performance.now();
      timer = setTimeout(() => setReached(true), Math.max(0, left));
    };
    follow();
    const stopWatching = onPageVisibility(follow);
    return () => {
      stop();
      stopWatching();
    };
  }, [ms, reached, onCover]);

  return reached;
}
