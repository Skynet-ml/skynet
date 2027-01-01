"use client";

import * as React from "react";

import { engineCall, useEngineRead } from "@/features/local-engine";
import type { SourceControlApi } from "@/features/local-engine/types";
import { text } from "../text";

type Access = Awaited<ReturnType<SourceControlApi["appAccess"]>>;

/** Says when the GitHub App of the user is not installed on the owner, so the requests use another login. */
export function AppAccessNote({ host, repository }: { host: string; repository: string }) {
  const read = React.useCallback(async () => {
    if (host.toLowerCase() !== "github.com") return null;
    const access = await engineCall<Access>("sourceControl", "appAccess", {
      kind: "github",
      host,
      repository,
    });
    return { repository, access };
  }, [host, repository]);
  const { data } = useEngineRead(read);
  if (data?.access !== "not-covered" || data.repository !== repository) return null;
  return (
    <p role="note" className="bg-muted/40 px-4 py-2 text-xs text-pretty text-muted-foreground">
      {text("app_not_installed", { owner: repository.split("/")[0] ?? repository })}
    </p>
  );
}
