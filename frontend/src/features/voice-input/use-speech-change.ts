"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { modelFailure } from "./lib";

/** Runs one change at a time, says why it failed, and then reads the state again. */
export function useSpeechChange(reload: () => Promise<void>) {
  const [busy, setBusy] = React.useState(false);
  const change = async (call: () => Promise<unknown>): Promise<boolean> => {
    setBusy(true);
    try {
      await call();
      await reload();
      return true;
    } catch (error) {
      toast.error(modelFailure(error));
      await reload();
      return false;
    } finally {
      setBusy(false);
    }
  };
  return { busy, change };
}
