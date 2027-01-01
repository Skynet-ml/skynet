"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";

import type { BrowserBridge } from "./browser-state";

/**
 * The questions that the desktop app asks in its own dialogs. The app fills the `{host}`-like
 * places itself. Without these texts it does not ask: it blocks the page, or stays on it.
 */
const browserTexts = () => ({
  certificate: {
    title: msg("agent.browser.cert_title"),
    authority: msg("agent.browser.cert_authority"),
    name: msg("agent.browser.cert_name"),
    date: msg("agent.browser.cert_date"),
    issuedTo: msg("agent.browser.cert_issued_to"),
    issuedBy: msg("agent.browser.cert_issued_by"),
    valid: msg("agent.browser.cert_valid"),
    fingerprint: msg("agent.browser.cert_fingerprint"),
    advice: msg("agent.browser.cert_advice"),
    adviceInterface: msg("agent.browser.cert_advice_interface"),
    trust: msg("agent.browser.cert_trust"),
    cancel: msg("shared.agent.cancel"),
    failedTitle: msg("agent.browser.cert_failed_title"),
    failed: msg("agent.browser.cert_failed"),
  },
  leave: {
    message: msg("agent.browser.leave_title"),
    detail: msg("agent.browser.leave_body"),
    leave: msg("agent.browser.leave_go"),
    stay: msg("agent.browser.leave_stay"),
  },
});

/** Gives the desktop app the texts of its page questions, in the user's language. */
export function useBrowserTexts(bridge: BrowserBridge | null): void {
  React.useEffect(() => {
    void bridge?.setTexts?.(browserTexts()).catch(() => undefined);
  }, [bridge]);
}
