import { msg } from "@/shared/lib/messages";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";

/** The engine did not give a group of settings; one more try reads them again. */
export function EngineLoadFailed({ busy, onRetry }: { busy: boolean; onRetry: () => void }) {
  return (
    <InlineErrorRow
      className="my-2"
      message={msg("settings.engine.load_failed")}
      action={
        <Button size="sm" variant="outline" disabled={busy} onClick={onRetry}>
          {msg("settings.retry")}
        </Button>
      }
    />
  );
}
