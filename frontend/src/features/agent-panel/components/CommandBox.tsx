"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CopyButton } from "@/shared/ui/copy-button";
import { Check } from "@/shared/ui/icons";

import { OutputBox } from "./OutputBox";

export interface ExecResult {
  output: string;
  /** The exit code the result states; null while the command runs or when it says none. */
  exitCode: number | null;
}

/**
 * Split an ``exec_command`` result into its output and its exit code.
 *
 * The backend writes the Codex unified exec shape: a few header lines
 * ("Process exited with code N" or "Process running with session ID N"),
 * then "Output:" and the text. Text in another shape is all output, with no
 * exit code, so the box never states a code the stream did not send.
 */
export function parseExecResult(text: string): ExecResult {
  const marker = text.startsWith("Output:\n") ? 0 : text.indexOf("\nOutput:\n");
  if (marker < 0) return { output: text, exitCode: null };
  const head = text.slice(0, marker);
  const output = text.slice(marker + (marker === 0 ? 8 : 9));
  const code = /^Process exited with code (-?\d+)$/m.exec(head);
  return { output, exitCode: code ? Number(code[1]) : null };
}

/** The step line for a command: its first line, as "Ran npm test" names it in Codex. */
export function commandSummary(cmd: string): string | null {
  const line = (cmd.trim().split("\n")[0] ?? "").trim();
  if (!line) return null;
  return line.length > 64 ? `${line.slice(0, 63)}…` : line;
}

/**
 * A shell command as Codex shows it: a "Shell" header, the command after a
 * muted "$" (two lines until clicked), its output in the output box, and a
 * footer with the exit status once the result states one. With `commandShown`
 * the line above holds the whole command, so the header only offers its copy.
 */
export function CommandBox({
  command,
  output,
  exitCode,
  isError = false,
  commandShown = false,
  access,
}: {
  command: string;
  output: string;
  exitCode: number | null;
  isError?: boolean;
  commandShown?: boolean;
  /** What the command asked for beyond the command sandbox, above its output. */
  access?: React.ReactNode;
}) {
  const [expanded, setExpanded] = React.useState(false);
  const copyCommand = (
    <CopyButton
      text={command}
      ariaLabel={msg("agent.tool.command.copy")}
      copiedAriaLabel={msg("auto.features.agent.panel.components.toolcallrow.literal.9")}
      stopPropagation
      className="absolute end-1 top-0 any-pointer-coarse:end-0 opacity-0 transition-opacity focus-visible:opacity-100 group-hover/command:opacity-100 any-pointer-coarse:opacity-100 motion-reduce:transition-none"
    />
  );
  return (
    <div
      data-testid="tool-command"
      className="min-w-0 overflow-hidden rounded-lg border border-border/40 bg-background/70 text-[0.6875rem]/[1.55]"
    >
      <div
        className={cn(
          "px-2 pt-1.5 font-medium text-muted-foreground/70",
          commandShown &&
            "group/command relative pb-1.5 any-pointer-coarse:flex any-pointer-coarse:min-h-[44px] any-pointer-coarse:items-center",
        )}
      >
        {msg("agent.tool.command.shell")}
        {commandShown && copyCommand}
      </div>
      {!commandShown && (
        <div className="group/command relative px-2 pb-1.5 pt-0.5" dir="ltr">
          <button
            type="button"
            aria-expanded={expanded}
            aria-label={`$ ${command}`}
            onClick={() => setExpanded((v) => !v)}
            className={cn(
              "block w-full whitespace-pre-wrap break-words pe-7 any-pointer-coarse:pe-[44px] text-start font-mono text-foreground/90",
              !expanded && "line-clamp-2",
            )}
          >
            <span className="text-muted-foreground/60">$ </span>
            {command}
          </button>
          {copyCommand}
        </div>
      )}
      {access}
      {output && (
        <div className="group/output relative border-t border-border/40 any-pointer-coarse:min-h-[45px]" dir="ltr">
          <OutputBox
            text={output}
            isError={isError}
            bare
            testId="tool-command-output"
            className="pe-9 any-pointer-coarse:py-[13px] any-pointer-coarse:pe-[48px]"
          />
          <CopyButton
            text={output}
            ariaLabel={msg("agent.tool.command.copy_output")}
            copiedAriaLabel={msg("auto.features.agent.panel.components.toolcallrow.literal.9")}
            stopPropagation
            className="absolute end-1.5 top-1.5 any-pointer-coarse:end-0 any-pointer-coarse:top-0 opacity-0 transition-opacity focus-visible:opacity-100 group-hover/output:opacity-100 any-pointer-coarse:opacity-100 motion-reduce:transition-none"
          />
        </div>
      )}
      {exitCode !== null && (
        <div
          data-testid="tool-command-status"
          className="flex items-center justify-end gap-1 border-t border-border/40 px-2 py-1 text-muted-foreground/70"
        >
          {exitCode === 0 ? (
            <>
              <Check className="size-3 shrink-0" aria-hidden />
              {msg("agent.tool.command.success")}
            </>
          ) : (
            formatMsg("agent.tool.command.exit_code", { code: exitCode })
          )}
        </div>
      )}
    </div>
  );
}
