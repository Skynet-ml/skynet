import type { CSSProperties, ReactNode } from "react";

/**
 * The opening frame: the evolution figure above the wordmark. The app splash
 * and the setup title both render it, so the handover between them never moves.
 *
 * The letters own the centre; the figure hangs above them so its changing
 * silhouette never shifts the letters off centre. A phone has no room for that:
 * there the figure scales with the letters, and the pair moves down by 166% of
 * the letters' height, which puts the standing human and the letters, as one
 * group, in the middle of the screen.
 */
export function SplashFrame({
  figure,
  wordmark,
  children,
  style,
}: {
  figure: ReactNode;
  wordmark: ReactNode;
  /** Anything that hangs from the frame, such as the setup title. */
  children?: ReactNode;
  style?: CSSProperties;
}) {
  return (
    <div className="relative flex splash-phone:translate-y-[166%]" style={style}>
      <div className="absolute bottom-full left-1/2 mb-3 flex w-max -translate-x-1/2 flex-col items-center splash-phone:mb-[3.2%] splash-phone:w-[80.6%] splash-phone:[&_svg]:h-auto splash-phone:[&_svg]:w-full">
        {figure}
      </div>
      {/* 72px-tall letters, narrowed on phones so the six-letter name never
          touches the screen edges. */}
      <div className="w-[min(86vw,372px)] splash-phone:w-[min(86vw,372px,80svh)]">{wordmark}</div>
      {children}
    </div>
  );
}
