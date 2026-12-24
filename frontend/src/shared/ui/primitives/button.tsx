"use client";

import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { Slot } from "radix-ui";

import { cn } from "@/shared/lib/utils";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
  useTooltipTriggerContext,
} from "@/shared/ui/primitives/tooltip";

const buttonVariants = cva(
  "inline-flex shrink-0 select-none items-center justify-center gap-2 rounded-md border border-transparent text-sm font-medium whitespace-nowrap outline-none cursor-pointer transform-gpu transition-[transform,background-color,color,border-color,box-shadow,opacity] duration-75 ease-out active:scale-[0.97] focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:pointer-events-none disabled:opacity-50 motion-reduce:transform-none motion-reduce:transition-none aria-invalid:border-destructive aria-invalid:ring-destructive/20 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default: "bg-ink-fill text-on-ink-fill hover:bg-ink-fill-hover",
        destructive:
          "bg-destructive text-white dark:text-primary-foreground hover:bg-destructive/90 focus-visible:ring-destructive/20",
        outline:
          "border-input bg-background hover:bg-accent hover:text-accent-foreground",
        secondary: "bg-secondary text-secondary-foreground hover:bg-secondary/80",
        ghost: "hover:bg-accent hover:text-accent-foreground",
        // No frame or fill at rest: the icon brightens and its own group-hover/btn motion plays.
        plain:
          "group/btn text-muted-foreground hover:text-foreground [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none",
        link: "h-auto border-none px-0 py-0 text-primary underline-offset-4 hover:underline",
      },
      size: {
        default: "h-9 px-4 py-2 has-[>svg]:px-3",
        xs: "h-7 gap-1 rounded-md px-2.5 text-xs has-[>svg]:px-2 [&_svg:not([class*='size-'])]:size-3",
        sm: "h-8 gap-1.5 rounded-md px-3 has-[>svg]:px-2.5",
        lg: "h-10 rounded-md px-5 has-[>svg]:px-4",
        pill: "h-10 rounded-full px-7 text-sm font-semibold has-[>svg]:px-5",
        "pill-sm": "h-8 rounded-full px-5 text-xs font-semibold has-[>svg]:px-3.5",
        "pill-lg": "h-12 rounded-full px-9 text-base font-semibold has-[>svg]:px-6",
        icon: "size-9 rounded-md",
        "icon-xs": "size-7 rounded-md [&_svg:not([class*='size-'])]:size-3.5",
        "icon-sm": "size-8 rounded-md",
        "icon-lg": "size-10 rounded-md",
      },
    },
    compoundVariants: [
      // Every icon button shows the hover box, fades it in over 150ms, and plays the icon motion (SKY-1330). An icon with
      // its own group-hover/btn motion, or a scale-x flip for RTL, keeps only its own transform.
      // X, + and - icons stay still: see data-still-icon in globals.css.
      {
        size: ["icon", "icon-xs", "icon-sm", "icon-lg"],
        className:
          "group/btn duration-150 [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110",
      },
      { variant: "plain", size: ["icon", "icon-xs", "icon-sm", "icon-lg"], className: "hover:bg-accent" },
    ],
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  },
);

type ButtonVariantProps = VariantProps<typeof buttonVariants>;
type ButtonSize = NonNullable<ButtonVariantProps["size"]>;
type IconButtonSize = Extract<ButtonSize, `icon${string}`>;
type ButtonProps = Omit<React.ComponentProps<"button">, "aria-label"> &
  Omit<ButtonVariantProps, "size"> & {
    asChild?: boolean;
    /** Icon-size buttons show their aria-label as a tooltip; false skips it for self-evident icons. */
    autoTooltip?: boolean;
  } & (
    | {
        size: IconButtonSize;
        "aria-label": string;
      }
    | {
        size?: Exclude<ButtonSize, IconButtonSize> | null;
        "aria-label"?: string;
      }
  );

function Button({
  className,
  variant = "default",
  size = "default",
  asChild = false,
  autoTooltip = true,
  "aria-label": ariaLabel,
  ...props
}: ButtonProps) {
  const hasExplicitTooltip = useTooltipTriggerContext();
  const Comp = asChild ? Slot.Root : "button";

  const button = (
    <Comp
      {...(!asChild ? { type: "button" as const } : {})}
      data-slot="button"
      data-variant={variant}
      data-size={size}
      aria-label={ariaLabel}
      className={cn(buttonVariants({ variant, size, className }))}
      {...props}
    />
  );

  if (typeof size !== "string" || !size.startsWith("icon") || hasExplicitTooltip || !autoTooltip) {
    return button;
  }

  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>{button}</TooltipTrigger>
        <TooltipContent>{ariaLabel}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}

export { Button };
