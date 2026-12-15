/** Initialize browser-side Sentry error monitoring when a public DSN is set. */

import * as Sentry from "@sentry/nextjs";

import {
  handleRouterTransitionStart,
  replayAllowedForUrl,
  scrubReplayEvent,
  scrubReplayRecordingEvent,
  scrubSentryBreadcrumb,
  scrubSentryEvent,
  scrubSentrySpan,
  scrubSentryTransaction,
  sentryTraceSampleRate,
} from "@/shared/lib/sentry-privacy";

const dsn = process.env.NEXT_PUBLIC_SENTRY_DSN;

Sentry.init({
  dsn,
  enabled: Boolean(dsn),
  environment: process.env.NEXT_PUBLIC_SENTRY_ENVIRONMENT ?? "development",
  sendDefaultPii: false,
  tracesSampleRate: sentryTraceSampleRate(process.env.NEXT_PUBLIC_SENTRY_TRACES_SAMPLE_RATE),
  // Replay only around errors, fully masked: it shows *what* the user did
  // before a crash without recording what they typed or looked at.
  replaysSessionSampleRate: 0,
  replaysOnErrorSampleRate: 1.0,
  integrations: [
    // A client event processor: Replay sends its replay_event through it, not
    // through beforeSend.
    { name: "ScrubReplayEvent", processEvent: scrubReplayEvent },
    ...(replayAllowedForUrl(window.location.href)
      ? [
          Sentry.replayIntegration({
            maskAllText: true,
            blockAllMedia: true,
            beforeAddRecordingEvent: scrubReplayRecordingEvent,
          }),
        ]
      : []),
  ],
  beforeSend: scrubSentryEvent,
  beforeSendTransaction: scrubSentryTransaction,
  // Standalone web vital spans skip beforeSendTransaction.
  beforeSendSpan: scrubSentrySpan,
  beforeBreadcrumb: scrubSentryBreadcrumb,
});

/** Stop Replay before a route change into a share page, then trace the change. */
export function onRouterTransitionStart(href: string, navigationType: string): void {
  handleRouterTransitionStart(href, navigationType, Sentry);
}
