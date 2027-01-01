"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import { useIssueList } from "../hooks/use-issue-list";
import type { IssueFilters, NewIssue } from "../types";
import { Issues, NO_FILTERS } from "./Issues";
import { OpenIssue } from "./OpenIssue";

/** The issues of the projects on this Mac. */
export function IssuesPage() {
  const [filters, setFilters] = React.useState<IssueFilters>(NO_FILTERS);
  const [openId, setOpenId] = React.useState<string | null>(null);
  const list = useIssueList(filters);

  const create = async (issue: NewIssue) => {
    try {
      setOpenId(await engineCall<string>("issues", "create", issue));
    } catch {
      toast.error(msg("issues.create_failed"));
      return false;
    }
    list.refresh();
    return true;
  };

  return (
    <Issues
      issues={list.issues}
      load={list.load}
      partial={list.partial}
      places={list.places}
      filters={filters}
      onFilters={setFilters}
      openId={openId}
      onOpen={setOpenId}
      onRetry={list.retry}
      onCreate={create}
      onMore={list.more}
      view={
        openId && (
          <OpenIssue
            key={openId}
            id={openId}
            row={list.issues.find(({ id }) => id === openId)}
            onBack={() => setOpenId(null)}
          />
        )
      }
    />
  );
}
