import { useEffect, useState } from "react";

const HIDDEN_GRACE_MS = 30_000;

/**
 * False once the tab has been hidden for 30 seconds, true again the moment it
 * shows. Live streams close on it: nobody watches them, and each open one keeps
 * the backend reading the database. The wait keeps a short switch to another
 * tab from closing and opening them.
 */
export function useTabActive(): boolean {
  const [active, setActive] = useState(true);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const update = () => {
      clearTimeout(timer);
      if (document.visibilityState === "visible") setActive(true);
      else timer = setTimeout(() => setActive(false), HIDDEN_GRACE_MS);
    };
    update();
    document.addEventListener("visibilitychange", update);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, []);
  return active;
}
