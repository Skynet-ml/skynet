"use client";

import { setDevicePrefs, useDevicePrefs, type DevicePrefs } from "@/shared/lib/device-prefs";
import { msg } from "@/shared/lib/messages";
import { GitPullRequest, ListNumbers, Target } from "@/shared/ui/icons";

import { ChatRowLayoutRow } from "./ChatRowLayoutRow";
import { PrefSelect, PrefSwitch } from "./PrefRows";

/** What the sidebar of the local app shows: its page links, the order of its groups and its chat rows. */
export function SidebarLinkRows() {
  const { sidebarIssues, sidebarPullRequests, sidebarGroupOrder } = useDevicePrefs();
  return (
    <>
      <PrefSwitch
        icon={Target}
        label={msg("settings.sidebar.issues")}
        description={msg("settings.sidebar.hidden_hint")}
        checked={sidebarIssues}
        onChange={(shown) => setDevicePrefs({ sidebarIssues: shown })}
      />
      <PrefSwitch
        icon={GitPullRequest}
        label={msg("settings.sidebar.pull_requests")}
        description={msg("settings.sidebar.hidden_hint")}
        checked={sidebarPullRequests}
        onChange={(shown) => setDevicePrefs({ sidebarPullRequests: shown })}
      />
      <PrefSelect<DevicePrefs["sidebarGroupOrder"]>
        icon={ListNumbers}
        label={msg("settings.sidebar.group_order")}
        description={msg("settings.sidebar.group_order.description")}
        value={sidebarGroupOrder}
        options={[
          { value: "updated", label: msg("settings.sidebar.group_order.updated") },
          { value: "created", label: msg("settings.sidebar.group_order.created") },
          { value: "manual", label: msg("settings.sidebar.group_order.manual") },
        ]}
        onChange={(next) => setDevicePrefs({ sidebarGroupOrder: next })}
      />
      <ChatRowLayoutRow />
    </>
  );
}
