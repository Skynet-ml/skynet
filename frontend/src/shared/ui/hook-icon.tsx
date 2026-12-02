import * as React from "react";

import type { Icon } from "@/shared/ui/icons";

// Phosphor has no hook; this one follows its bold 256-unit grid so it sits
// level with the other step icons.
export const HookIcon = React.forwardRef<SVGSVGElement, React.SVGProps<SVGSVGElement>>(
  function HookIcon(props, ref) {
    return (
      <svg
        ref={ref}
        viewBox="0 0 256 256"
        fill="none"
        stroke="currentColor"
        strokeWidth={24}
        strokeLinecap="round"
        strokeLinejoin="round"
        data-hook-icon=""
        {...props}
      >
        <circle cx="148" cy="44" r="20" />
        <path d="M148 64v104a48 48 0 0 1-96 0v-28l28 28" />
      </svg>
    );
  },
) as unknown as Icon;
