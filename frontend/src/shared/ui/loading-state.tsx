import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Spinner } from "@/shared/ui/spinner";

interface LoadingStateProps {
  /** Visible caption under the spinner (also what screen readers announce). */
  label?: string;
  /** Screen-reader-only label when there is no visible caption. */
  srLabel?: string;
  /** Route-level fallback: a taller box, and the ring at its startup-screen size. */
  fullPage?: boolean;
  className?: string;
}

/**
 * The app's one loader for content whose shape is not known yet: an artifact, a
 * drawing, a page that a link opens. It shows the startup screen's ring. Content
 * with a known layout shows its skeleton instead. The loader stays blank for its
 * first 150 ms, so a fast load never flashes a spinner.
 */
export function LoadingState({ label, srLabel, fullPage = false, className }: LoadingStateProps) {
  return (
    <div
      role="status"
      className={cn(
        "flex flex-col items-center justify-center gap-4 py-10",
        "animate-in fade-in duration-150 [animation-delay:150ms] [animation-fill-mode:backwards] motion-reduce:animate-none",
        fullPage && "min-h-[60dvh]",
        className,
      )}
    >
      <Spinner size={fullPage ? "boot" : "page"} className="text-primary" />
      {label ? (
        <p className="text-center text-sm text-muted-foreground">{label}</p>
      ) : (
        <span className="sr-only">{srLabel ?? msg("share.loading")}</span>
      )}
    </div>
  );
}
