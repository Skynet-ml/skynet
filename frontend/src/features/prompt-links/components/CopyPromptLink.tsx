"use client";

import { toast } from "react-toastify";
import { useEngineReady } from "@/features/local-runtime";
import { cliModelName, HOST_CLI_PROVIDERS } from "@/shared/lib/cli-providers";
import { msg } from "@/shared/lib/messages";
import { modelDisplayName } from "@/shared/lib/model-provider";
import { CopyPromptLinkItems } from "./CopyPromptLinkItems";

/** The copy rows of the composer's add menu, for the draft now; nothing while the engine is off. */
export function CopyPromptLink({
  prompt,
  repo,
  model,
}: {
  prompt: string;
  /** `owner/name` on GitHub. */
  repo?: string | null;
  /** The model id of the chat. */
  model?: string | null;
}) {
  if (!useEngineReady()) return null;
  return (
    <CopyPromptLinkItems
      origin={window.location.origin}
      prompt={prompt}
      context={{
        repo: repo ?? undefined,
        cli: model ? HOST_CLI_PROVIDERS[model.split("/")[0] ?? ""] : undefined,
        model: model ? cliModelName(model, modelDisplayName(model)) : undefined,
      }}
      onCopy={(link) =>
        void navigator.clipboard.writeText(link).then(
          () => toast.success(msg("share.link_copied")),
          () => toast.error(msg("clipboard.copy_failed")),
        )
      }
    />
  );
}
