"use client";

import { motion, useReducedMotion, type HTMLMotionProps } from "motion/react";
import * as React from "react";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";

// One motion for the highlight of every tab row and segment control: a slide
// that stops at its item. The class is the same timing for CSS transitions
// (--duration-dialog-in, --ease-snappy).
export const HIGHLIGHT_TRANSITION = {
  type: "tween",
  duration: 0.2,
  ease: [0.2, 0.8, 0.2, 1],
} as const;
export const HIGHLIGHT_EASE_CLASS =
  "duration-[var(--duration-dialog-in)] ease-[var(--ease-snappy)] motion-reduce:transition-none";

export const FadeIn = React.memo(function FadeIn({
  children,
  delay = 0,
  direction = "up",
  className,
  ...props
}: {
  children: React.ReactNode;
  delay?: number;
  /** "none" fades in place, for content that replaces a still skeleton. */
  direction?: "up" | "down" | "left" | "right" | "none";
  className?: string;
} & Omit<HTMLMotionProps<"div">, "initial" | "whileInView" | "viewport" | "transition">) {
  const shouldReduceMotion = useReducedMotion();
  const offsets = {
    up: { y: 24 },
    down: { y: -24 },
    left: { x: 24 },
    right: { x: -24 },
    none: {},
  };

  return (
    <motion.div
      initial={shouldReduceMotion ? false : { opacity: 0, ...offsets[direction] }}
      whileInView={shouldReduceMotion ? undefined : { opacity: 1, x: 0, y: 0 }}
      viewport={{ once: true, margin: "-60px" }}
      transition={
        shouldReduceMotion ? undefined : { duration: 0.5, delay, ease: [0.2, 0.8, 0.2, 1] }
      }
      className={className}
      {...props}
    >
      {children}
    </motion.div>
  );
});

export const StaggerContainer = React.memo(function StaggerContainer({
  children,
  className,
  staggerDelay = 0.08,
}: {
  children: React.ReactNode;
  className?: string;
  staggerDelay?: number;
}) {
  const shouldReduceMotion = useReducedMotion();
  return (
    <motion.div
      initial={shouldReduceMotion ? false : "hidden"}
      whileInView={shouldReduceMotion ? undefined : "visible"}
      viewport={{ once: true, margin: "-40px" }}
      variants={{
        hidden: {},
        visible: { transition: { staggerChildren: staggerDelay } },
      }}
      className={className}
    >
      {children}
    </motion.div>
  );
});

export const StaggerItem = React.memo(function StaggerItem({
  children,
  className,
}: {
  children: React.ReactNode;
  className?: string;
}) {
  const shouldReduceMotion = useReducedMotion();
  return (
    <motion.div
      variants={
        shouldReduceMotion
          ? undefined
          : {
              hidden: { opacity: 0, y: 20, scale: 0.97 },
              visible: {
                opacity: 1,
                y: 0,
                scale: 1,
                transition: { duration: 0.45, ease: [0.2, 0.8, 0.2, 1] },
              },
            }
      }
      className={className}
    >
      {children}
    </motion.div>
  );
});

export function TiltCard({
  children,
  className,
  onClick,
}: {
  children: React.ReactNode;
  className?: string;
  onClick?: () => void;
}) {
  const ref = React.useRef<HTMLDivElement>(null);
  const shouldReduceMotion = useReducedMotion();

  const handleMouseMove = React.useCallback(
    (e: React.MouseEvent<HTMLDivElement>) => {
      if (shouldReduceMotion) return;
      const el = ref.current;
      if (!el) return;
      const rect = el.getBoundingClientRect();
      const x = (e.clientX - rect.left) / rect.width - 0.5;
      const y = (e.clientY - rect.top) / rect.height - 0.5;
      el.style.transform = `perspective(800px) rotateY(${x * 6}deg) rotateX(${-y * 6}deg) translateY(-2px)`;
    },
    [shouldReduceMotion],
  );

  const handleMouseLeave = React.useCallback(() => {
    const el = ref.current;
    if (!el) return;
    el.style.transform = "perspective(800px) rotateY(0deg) rotateX(0deg) translateY(0)";
  }, []);

  const interactive = onClick != null;
  const handleKeyDown = React.useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      if (!onClick) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        onClick();
      }
    },
    [onClick],
  );

  return (
    <div
      ref={ref}
      className={`${className ?? ""}${interactive ? " cursor-pointer" : ""}`}
      onMouseMove={handleMouseMove}
      onMouseLeave={handleMouseLeave}
      onClick={onClick}
      onKeyDown={interactive ? handleKeyDown : undefined}
      role={interactive ? "button" : undefined}
      tabIndex={interactive ? 0 : undefined}
      style={{
        transition: "transform 400ms cubic-bezier(0.2, 0.8, 0.2, 1)",
        willChange: shouldReduceMotion ? undefined : "transform",
      }}
    >
      {children}
    </div>
  );
}

const formatInteger = (value: number) => Math.round(value).toLocaleString(getActiveIntlLocale());

/**
 * The app-standard rolling number. It shows its first value at once and rolls to each later one
 * from the figure on screen, so a change during a roll never jumps back. Screen readers get only
 * the final value.
 */
export function AnimatedNumber({
  value,
  duration = 0.6,
  format = formatInteger,
  className,
}: {
  value: number;
  duration?: number;
  /** Text of a value; it also gets the fractions between two values. */
  format?: (value: number) => string;
  className?: string;
}) {
  const reduce = useReducedMotion();
  const [shown, setShown] = React.useState(value);
  const from = React.useRef(value);
  const ref = React.useRef<HTMLSpanElement>(null);
  const hasBeenVisible = React.useRef(false);
  // A test DOM has no animation frames; it shows the final figure.
  const still = reduce || typeof requestAnimationFrame !== "function";

  React.useEffect(() => {
    if (still) {
      from.current = value;
      setShown(value);
      return;
    }
    if (from.current === value) return;
    const el = ref.current;
    if (!el) return;

    let frame = 0;
    const roll = () => {
      const origin = from.current;
      const start = performance.now();
      frame = requestAnimationFrame(function step(now) {
        // The first frame can carry a time from before `start`.
        const t = Math.min(Math.max((now - start) / (duration * 1000), 0), 1);
        const current = t === 1 ? value : origin + (value - origin) * (1 - (1 - t) ** 3);
        from.current = current;
        setShown(current);
        if (t < 1) frame = requestAnimationFrame(step);
      });
    };

    if (hasBeenVisible.current || typeof IntersectionObserver !== "function") {
      roll();
      return () => cancelAnimationFrame(frame);
    }
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (!entry?.isIntersecting) return;
        hasBeenVisible.current = true;
        observer.disconnect();
        roll();
      },
      { threshold: 0.3 },
    );
    observer.observe(el);
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
    };
  }, [value, duration, still]);

  return (
    <span ref={ref} className={cn("relative tabular-nums", className)}>
      <span aria-hidden="true">{format(still ? value : shown)}</span>
      <span className="sr-only select-none">{format(value)}</span>
    </span>
  );
}
