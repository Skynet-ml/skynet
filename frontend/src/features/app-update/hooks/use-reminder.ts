import { useEffect, useState } from "react";

/** "Remind me in one hour" stores the time the ready button shows again. */
export const UPDATE_REMINDER_KEY = "skynet-update-reminder-at-ms";
const REMIND_AFTER_MS = 60 * 60 * 1000;

function storedReminder(): number {
  try {
    const at = Number(window.localStorage.getItem(UPDATE_REMINDER_KEY));
    return Number.isFinite(at) ? at : 0;
  } catch {
    return 0;
  }
}

/** Whether a reminder still waits, and the call that starts one. Use it only in the browser. */
export function useReminder(): { waiting: boolean; remindLater: () => void } {
  const [remindAt, setRemindAt] = useState(storedReminder);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (remindAt <= now) return;
    const timer = window.setTimeout(() => setNow(Date.now()), remindAt - now);
    return () => window.clearTimeout(timer);
  }, [remindAt, now]);

  return {
    waiting: remindAt > now,
    remindLater: () => {
      const at = Date.now() + REMIND_AFTER_MS;
      try {
        window.localStorage.setItem(UPDATE_REMINDER_KEY, String(at));
      } catch {
        // Without storage the reminder lasts until the page reloads.
      }
      setNow(Date.now());
      setRemindAt(at);
    },
  };
}
