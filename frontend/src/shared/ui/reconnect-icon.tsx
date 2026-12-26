import { ArrowsClockwise } from "@/shared/ui/icons";

/** The one icon for "connect again"; it turns when its button is hovered or pressed. */
export function ReconnectIcon() {
  return (
    <ArrowsClockwise
      className="size-4 group-hover/btn:rotate-90 group-active/btn:rotate-180"
      aria-hidden="true"
    />
  );
}
