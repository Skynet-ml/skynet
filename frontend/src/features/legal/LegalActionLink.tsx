import { ArrowLeft } from "@/shared/ui/icons";
import { LinkButton } from "@/shared/ui/link-button";

/**
 * Outline "Return to Skynet" link-button in the legal page header. Built on
 * `LinkButton`, which keeps the link a real element across the Server
 * Component boundary of `LegalDocument`.
 *
 * Args:
 *   href: Link target.
 *   label: Visible text (hidden below `sm`, which keeps it as the aria-label).
 */
export function LegalActionLink({ href, label }: { href: string; label: string }) {
  return (
    <LinkButton href={href} size="sm" className="min-h-[44px] lg:min-h-0" aria-label={label}>
      <ArrowLeft className="size-4 rtl:rotate-180" aria-hidden="true" />
      <span className="hidden sm:inline">{label}</span>
    </LinkButton>
  );
}
