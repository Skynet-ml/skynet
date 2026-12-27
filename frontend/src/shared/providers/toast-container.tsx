"use client";

import { cssTransition, toast, ToastContainer as ReactToastContainer } from "react-toastify";
import { mergeRepeatedToasts } from "@/shared/lib/toast-repeat";
import { getActiveDir } from "@/shared/lib/runtime-locale";

mergeRepeatedToasts(toast);

// A short fade and slide from the inline end edge; the keyframes are in globals.css.
const TOAST_TRANSITION = cssTransition({
  enter: "toast-enter",
  exit: "toast-exit",
  collapseDuration: 160,
});

export function ToastContainer() {
  // Follow the active locale: Hebrew toasts read RTL and anchor at the inline
  // edge (bottom-left); English toasts read LTR and mirror to bottom-right, away
  // from the now-left-hand sidebar.
  const isRtl = getActiveDir() === "rtl";
  return (
    <ReactToastContainer
      position={isRtl ? "bottom-left" : "bottom-right"}
      transition={TOAST_TRANSITION}
      autoClose={4000}
      hideProgressBar={false}
      newestOnTop
      closeOnClick
      closeButton={false}
      rtl={isRtl}
      pauseOnFocusLoss={false}
      draggable
      pauseOnHover
      theme="light"
      toastClassName="text-sm !py-3 !px-4"
    />
  );
}
