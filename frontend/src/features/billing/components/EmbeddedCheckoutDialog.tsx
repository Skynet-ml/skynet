import * as React from "react";
// The pure entry loads Stripe.js only on the first loadStripe call, not when this chunk loads.
import { loadStripe } from "@stripe/stripe-js/pure";
import type { Stripe, StripeEmbeddedCheckout } from "@stripe/stripe-js";
import { toast } from "react-toastify";
import { msg } from "@/shared/lib/messages";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { LoadingState } from "@/shared/ui/loading-state";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";

// loadStripe injects Stripe.js once; one promise per key keeps a reopened dialog from loading it again.
const stripeByKey = new Map<string, Promise<Stripe | null>>();

function stripeFor(publishableKey: string): Promise<Stripe | null> {
  let stripe = stripeByKey.get(publishableKey);
  if (!stripe) {
    stripe = loadStripe(publishableKey).then((loaded) => {
      if (!loaded) throw new Error("Stripe.js did not load");
      return loaded;
    });
    // A failed load (offline, blocked script) must not stick: the next open tries again.
    stripe.catch(() => stripeByKey.delete(publishableKey));
    stripeByKey.set(publishableKey, stripe);
  }
  return stripe;
}

// Stripe allows one form at a time, also while one still loads. Each open waits until the form of
// the open before it is gone, so a quick close and reopen does not get the second form refused.
let lastForm: Promise<void> = Promise.resolve();

export interface EmbeddedCheckoutSession {
  clientSecret: string;
  publishableKey: string;
}

/**
 * The Stripe card form inside the app, so the desktop app takes a payment without a browser.
 * `onComplete` runs once Stripe confirms the payment; the webhook then credits the wallet.
 * `onClose` gets `failed` when the form could not load, so no payment can be in flight.
 */
export function EmbeddedCheckoutDialog({
  session,
  onClose,
  onComplete,
}: {
  session: EmbeddedCheckoutSession;
  onClose: (failed?: boolean) => void;
  onComplete: () => void;
}) {
  // Stripe does not accept new options after mount, so the callback goes through a ref.
  const completeRef = React.useRef(onComplete);
  React.useEffect(() => {
    completeRef.current = onComplete;
  }, [onComplete]);
  const closeRef = React.useRef(onClose);
  React.useEffect(() => {
    closeRef.current = onClose;
  }, [onClose]);
  const slot = React.useRef<HTMLDivElement>(null);
  const [ready, setReady] = React.useState(false);
  const wait = useWait({ key: "checkout-form", active: !ready });
  // The form is mounted here, not with react-stripe-js, because its provider does not catch a failed
  // load or a refused session (a key in the wrong mode, an expired secret). Both close with a toast.
  React.useEffect(() => {
    let live = true;
    let page: StripeEmbeddedCheckout | null = null;
    let release = () => {};
    stripeFor(session.publishableKey)
      .then((stripe) => {
        // An effect that already ended must not make a form.
        if (!live || !stripe) return null;
        const previous = lastForm;
        lastForm = new Promise<void>((resolve) => {
          release = resolve;
        });
        return previous.then(() =>
          live
            ? stripe.createEmbeddedCheckoutPage({
                clientSecret: session.clientSecret,
                onComplete: () => completeRef.current(),
              })
            : null,
        );
      })
      .then((created) => {
        if (!created) {
          release();
          return;
        }
        if (!live || !slot.current) {
          created.destroy();
          release();
          return;
        }
        page = created;
        created.mount(slot.current);
        setReady(true);
      })
      .catch(() => {
        release();
        if (!live) return;
        toast.error(msg("billing.checkout.error"));
        closeRef.current(true);
      });
    return () => {
      live = false;
      if (page) {
        page.destroy();
        release();
      }
    };
  }, [session.publishableKey, session.clientSecret]);

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      {/* A stray click outside must not drop a card the user typed or a payment in progress. */}
      <DialogContent
        onInteractOutside={(event) => event.preventDefault()}
        className="max-h-[90vh] w-[min(32rem,94vw)] max-w-[min(32rem,94vw)] overflow-y-auto sm:max-w-lg"
      >
        <DialogTitleRow title={msg("billing.action.add_funds")} />
        <div className="relative min-h-[24rem]">
          {!ready && (
            <>
              <LoadingState className="absolute inset-0 py-0" />
              <WaitProgress
                wait={wait}
                label={msg("billing.checkout.loading")}
                className="absolute inset-x-0 bottom-[25%] mx-auto"
              />
            </>
          )}
          <div ref={slot} data-testid="embedded-checkout" />
        </div>
      </DialogContent>
    </Dialog>
  );
}
