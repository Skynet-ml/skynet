"use client";

import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { toast } from "react-toastify";
import {
  listMcpTools,
  mcpConnectionSource,
  updateMcpConnection,
  type McpConnection,
  type McpTool,
  type McpToolApproval,
} from "@/shared/lib/api";
import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { formatMsg, msg } from "@/shared/lib/messages";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { radioNavigationIndex } from "@/shared/lib/radio-navigation";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import { ChatCenteredDots, Lightning, ShieldCheck } from "@/shared/ui/icons";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { HIGHLIGHT_TRANSITION } from "@/shared/ui/motion";
import { Bone, Skeleton, TextBone } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";

const TOAST_OPTIONS = { position: "top-center" } as const;

const MODES: readonly McpToolApproval[] = ["auto", "prompt", "approve"];

const MODE_ICON = { auto: Lightning, prompt: ChatCenteredDots, approve: ShieldCheck } as const;

// The chat mode hues, so the totals read like the chat's own mode control.
const MODE_HUE: Record<McpToolApproval, string> = {
  auto: "var(--mode-auto)",
  prompt: "var(--mode-supervised)",
  approve: "var(--mode-auto-accept-edits)",
};

const EASE_OUT = [0.22, 1, 0.36, 1] as const;

/**
 * Turn an MCP tool name into a title: ``search_files`` becomes "Search files".
 *
 * Args:
 *   name: The MCP tool name.
 *
 * Returns:
 *   The name with spaces between its words and a capital first letter.
 */
function toolTitle(name: string): string {
  const words = name
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .replace(/[_\-.]+/g, " ")
    .trim()
    .toLowerCase();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : name;
}

/**
 * Pick how runs call one tool: a sliding pill over one icon per mode, each
 * with a tooltip. A ``radiogroup`` with roving focus and arrow keys.
 *
 * Args:
 *   value: The tool's mode.
 *   onChange: Called with the mode the user picks.
 *   label: The accessible name of the group.
 *   disabled: Lock every mode while a save runs. The group and each radio
 *     get ``aria-disabled`` and the handlers ignore input, so focus stays on the
 *     selected radio (a ``disabled`` button would drop focus to the body).
 */
function ModeSlider({
  value,
  onChange,
  label,
  disabled = false,
}: {
  value: McpToolApproval;
  onChange: (mode: McpToolApproval) => void;
  label: string;
  disabled?: boolean;
}) {
  const reduce = useReducedMotion();
  const index = Math.max(0, MODES.indexOf(value));
  const inset = 2;
  const segment = `((100% - ${2 * inset + inset * (MODES.length - 1)}px) / ${MODES.length})`;

  const move = (from: number, key: string, target: HTMLElement) => {
    const next = radioNavigationIndex(key, from, MODES.length, getActiveDir() === "rtl");
    const mode = next === null ? undefined : MODES[next];
    if (next === null || mode === undefined) return false;
    // A locked group still owns its navigation keys, so they do not scroll the page.
    if (disabled) return true;
    onChange(mode);
    target.parentElement?.querySelectorAll<HTMLButtonElement>('[role="radio"]')[next]?.focus();
    return true;
  };

  return (
    <div
      role="radiogroup"
      aria-label={label}
      aria-disabled={disabled || undefined}
      className="relative inline-grid shrink-0 grid-cols-3 gap-0.5 rounded-[calc(var(--radius-soft)+0.125rem)] bg-muted p-0.5"
    >
      <motion.span
        aria-hidden="true"
        className="pointer-events-none absolute rounded-soft bg-primary-fill shadow-[0_1px_2px_rgb(0_0_0/0.12)]"
        initial={false}
        animate={{ insetInlineStart: `calc(${inset}px + ${index} * (${segment} + ${inset}px))` }}
        transition={reduce ? { duration: 0 } : HIGHLIGHT_TRANSITION}
        style={{ top: inset, bottom: inset, width: `calc(${segment})` }}
      />
      {MODES.map((mode, i) => {
        const Icon = MODE_ICON[mode];
        const selected = mode === value;
        const name = msg(`connectors.mcp.mode.${mode}`);
        return (
          <Tooltip key={mode}>
            <TooltipTrigger asChild>
              <button
                type="button"
                role="radio"
                aria-checked={selected}
                aria-disabled={disabled || undefined}
                aria-label={name}
                tabIndex={i === index ? 0 : -1}
                onKeyDown={(event) => {
                  if (move(i, event.key, event.currentTarget)) event.preventDefault();
                }}
                onClick={() => {
                  if (!disabled) onChange(mode);
                }}
                className={cn(
                  "relative z-10 flex min-h-7 w-8 items-center justify-center rounded-soft transition-colors duration-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45",
                  disabled ? "cursor-default" : "cursor-pointer",
                  selected
                    ? "text-primary-foreground"
                    : cn("text-foreground/50", !disabled && "hover:text-foreground"),
                )}
              >
                <motion.span
                  className="flex"
                  initial={false}
                  animate={selected && !reduce ? { scale: [0.7, 1.12, 1] } : { scale: 1 }}
                  transition={{ duration: 0.32, ease: EASE_OUT }}
                >
                  <Icon
                    className="size-3.5"
                    weight={selected ? "fill" : "bold"}
                    aria-hidden="true"
                  />
                </motion.span>
              </button>
            </TooltipTrigger>
            <TooltipContent className="max-w-56 text-center leading-relaxed" dir={getActiveDir()}>
              <span className="block font-medium">{name}</span>
              <span className="block opacity-80">{msg(`connectors.mcp.mode_tip.${mode}`)}</span>
            </TooltipContent>
          </Tooltip>
        );
      })}
    </div>
  );
}

/** The title of one tool and, right below it, its description. */
function ToolText({ tool }: { tool: McpTool }) {
  return (
    <div className="flex min-w-0 flex-1 flex-col gap-0.5">
      <span
        title={tool.name}
        dir="auto"
        className="truncate text-start text-[0.8125rem] font-medium leading-5 text-foreground"
      >
        {toolTitle(tool.name)}
      </span>
      {tool.description && (
        <span
          dir="auto"
          className="line-clamp-2 text-start text-xs leading-relaxed text-muted-foreground"
        >
          {tool.description}
        </span>
      )}
    </div>
  );
}

/** The tool list while it loads: a totals bar and bones in the shape of a tool row. */
function ToolsSkeleton({ layoutKey, wait }: { layoutKey: string; wait: Wait | null }) {
  const rows = useSkeletonRows(layoutKey, 48, 3);
  // The server had no tools the last time, so its bone is the one line that it showed.
  if (rows === 0) {
    return (
      <div className="relative mt-2 border-t border-border/50 pt-2 text-xs">
        <span role="status" className="sr-only">
          {msg("share.loading")}
        </span>
        <WaitProgress floating wait={wait} label={msg("share.loading")} />
        <TextBone>{msg("connectors.mcp.tools_empty")}</TextBone>
      </div>
    );
  }
  return (
    <div className="relative mt-2 border-t border-border/50 pt-2.5">
      <span role="status" className="sr-only">
        {msg("share.loading")}
      </span>
      <WaitProgress floating wait={wait} label={msg("share.loading")} />
      <div aria-hidden="true" className="flex flex-col gap-1.5">
        <Skeleton borderRadius={0} className="h-8" containerClassName="flex" />
        <ul className="flex flex-col divide-y divide-border/50 px-3">
          {Array.from({ length: rows }, (_, row) => (
            <li key={row} className="flex items-start gap-4 py-2.5 last:pb-0.5">
              <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                <Skeleton width="35%" height={12} containerClassName="flex h-5 items-center" />
                <Skeleton width="70%" height={10} containerClassName="flex h-5 items-center" />
              </div>
              <Bone className="h-8 w-26 rounded-lg any-pointer-coarse:h-[48px] any-pointer-coarse:w-[140px]" />
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}

/**
 * The tools of one connected MCP server, each with how a run may call it.
 * A mode change saves at once with ``PATCH``; a failed save puts the old mode back.
 */
export function McpToolApprovals({
  connection,
  onChange,
}: {
  connection: McpConnection;
  onChange: (connection: McpConnection) => void;
}) {
  const [tools, setTools] = React.useState<McpTool[] | null>(null);
  const layoutKey = `connectors:tools:${connection.id}`;
  useRememberedCount(layoutKey, tools ? tools.length : null);
  const [error, setError] = React.useState<string | null>(null);
  const [nonce, setNonce] = React.useState(0);
  // One save at a time, as in the local list: quick changes never send two PATCHes at once.
  const [saving, setSaving] = React.useState(false);
  const source = mcpConnectionSource(connection);
  const wait = useWait({
    key: "connectors:tools",
    subject: `${source}:${connection.id}:${nonce}`,
    active: tools === null && error === null,
    failed: error !== null,
    typicalMs: 3000,
  });

  React.useEffect(() => {
    let cancelled = false;
    setError(null);
    listMcpTools(connection.id, source)
      .then((res) => {
        if (!cancelled) setTools(res.tools);
      })
      .catch((err) => {
        if (!cancelled) setError(userErrorMessage(err, msg("connectors.mcp.tools_error")));
      });
    return () => {
      cancelled = true;
    };
  }, [connection.id, source, nonce]);

  const setMode = async (tool: string, mode: McpToolApproval) => {
    const before = tools?.find((t) => t.name === tool)?.approval;
    if (before === mode) return;
    setTools((list) => list?.map((t) => (t.name === tool ? { ...t, approval: mode } : t)) ?? list);
    setSaving(true);
    try {
      onChange(
        await updateMcpConnection(connection.id, { tool_approvals: { [tool]: mode } }, source),
      );
    } catch (err) {
      // Undo only this save: other tools, or a later save of this tool, keep their mode.
      if (before !== undefined) {
        setTools(
          (list) =>
            list?.map((t) =>
              t.name === tool && t.approval === mode ? { ...t, approval: before } : t,
            ) ?? list,
        );
      }
      toast.error(userErrorMessage(err, msg("connectors.toast.failed")), TOAST_OPTIONS);
    } finally {
      setSaving(false);
    }
  };

  if (error) {
    return (
      <div className="mt-2 flex items-center justify-between gap-3 border-t border-border/50 pt-2">
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
        <RetryIconButton label={msg("connectors.retry")} onClick={() => setNonce((n) => n + 1)} />
      </div>
    );
  }
  if (tools === null) return <ToolsSkeleton layoutKey={layoutKey} wait={wait} />;
  if (tools.length === 0) {
    return (
      <p className="mt-2 border-t border-border/50 pt-2 text-xs text-muted-foreground">
        {msg("connectors.mcp.tools_empty")}
      </p>
    );
  }

  return (
    <McpToolList
      label={formatMsg("connectors.mcp.tools", { name: connection.title })}
      tools={tools}
      onModeChange={(tool, mode) => void setMode(tool, mode)}
      disabled={saving}
    />
  );
}

/**
 * A server's tools under a totals header: each row shows the tool's title and
 * description, with its mode slider on the same row.
 *
 * Args:
 *   label: The accessible name and header text of the list.
 *   tools: The tools with their modes.
 *   onModeChange: Called with a tool's name and the mode the user picks.
 *   disabled: Lock every slider while a save runs.
 */
export function McpToolList({
  label,
  tools,
  onModeChange,
  disabled = false,
}: {
  label: string;
  tools: McpTool[];
  onModeChange: (tool: string, mode: McpToolApproval) => void;
  disabled?: boolean;
}) {
  const reduce = useReducedMotion();
  const sliderLabel = (tool: McpTool) => formatMsg("connectors.mcp.tool_mode", { tool: tool.name });
  // Rows fade in one after another, in the place of their bones; the stagger
  // stops early so long lists open fast.
  const rowMotion = (i: number) =>
    reduce
      ? {}
      : {
          initial: { opacity: 0 },
          animate: { opacity: 1 },
          transition: { duration: 0.26, ease: EASE_OUT, delay: Math.min(i, 10) * 0.025 },
        };

  const counts = MODES.map((mode) => ({
    mode,
    count: tools.filter((t) => t.approval === mode).length,
  }));

  return (
    <div className="mt-2 flex flex-col gap-1.5 border-t border-border/50 pt-2.5">
      <div className="flex items-center gap-3 rounded-lg bg-muted/50 px-3 py-2">
        <span className="min-w-0 truncate text-xs font-medium text-foreground">{label}</span>
        <span className="ms-auto flex shrink-0 items-center gap-3">
          {counts.map(({ mode, count }) => {
            const Icon = MODE_ICON[mode];
            return (
              <span
                key={mode}
                className="flex items-center gap-1 text-xs tabular-nums text-muted-foreground"
              >
                <span className="sr-only">{`${msg(`connectors.mcp.mode.${mode}`)}: ${count}`}</span>
                <Icon
                  className="size-3.5"
                  weight="fill"
                  style={{ color: MODE_HUE[mode] }}
                  aria-hidden="true"
                />
                <motion.span
                  key={count}
                  aria-hidden="true"
                  initial={reduce ? false : { opacity: 0, y: -3 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ duration: 0.2, ease: EASE_OUT }}
                >
                  {count}
                </motion.span>
              </span>
            );
          })}
        </span>
      </div>
      <ul aria-label={label} className="flex flex-col divide-y divide-border/50 px-3">
        {tools.map((tool, i) => (
          <motion.li
            key={tool.name}
            {...rowMotion(i)}
            className="flex items-start gap-4 py-2.5 last:pb-0.5"
          >
            <ToolText tool={tool} />
            <ModeSlider
              value={tool.approval}
              onChange={(mode) => onModeChange(tool.name, mode)}
              label={sliderLabel(tool)}
              disabled={disabled}
            />
          </motion.li>
        ))}
      </ul>
    </div>
  );
}

/**
 * Grow a server row open over its tool list, and fold it shut again.
 *
 * Args:
 *   show: Whether the tool list is open.
 *   children: The tool list.
 */
export function ToolsReveal({ show, children }: { show: boolean; children: React.ReactNode }) {
  const reduce = useReducedMotion();
  return (
    <AnimatePresence initial={false}>
      {show && (
        // Height and opacity together, so the row grows open and folds shut
        // instead of the list popping in under it.
        <motion.div
          key="tools"
          initial={reduce ? false : { height: 0, opacity: 0 }}
          animate={{ height: "auto", opacity: 1 }}
          exit={reduce ? { opacity: 0, transition: { duration: 0 } } : { height: 0, opacity: 0 }}
          transition={{
            height: { duration: 0.32, ease: EASE_OUT },
            opacity: { duration: 0.2, ease: "easeOut" },
          }}
          className="overflow-hidden"
        >
          {children}
        </motion.div>
      )}
    </AnimatePresence>
  );
}
