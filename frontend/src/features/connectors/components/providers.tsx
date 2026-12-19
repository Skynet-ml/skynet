"use client";

import type * as React from "react";
import { Github, HuggingFace, Langfuse, Notion } from "@lobehub/icons";
import { Bitbucket, GitLab } from "@/shared/ui/brand-marks";
import {
  saveConnectorCredentials,
  saveHuggingFaceToken,
  startConnectorOAuth,
  startHuggingFaceOAuth,
  type ConnectorListResponse,
  type ConnectorProvider,
  type ConnectorStatus,
  type McpConnection,
} from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";

/** One input of a provider's pasted-credentials form. */
export interface CredentialField {
  key: string;
  label: string;
  placeholder?: string;
  /** Rendered as a password input (or a masked textarea) and never echoed back. */
  secret?: boolean;
  /** Multi-line paste target: service-account keys, connection strings. */
  multiline?: boolean;
  required?: boolean;
}

/** Section a provider is listed under, in menus and on the Connectors tab. */
export type ProviderCategory = "hubs" | "files" | "docs" | "traces";

/** What the Connectors list and the import dialogs need to draw and link one dataset connector. */
export interface ProviderMeta {
  id: ConnectorProvider;
  name: string;
  /** Round brand mark for dialog headers. */
  Avatar: React.ComponentType<{ size: number }>;
  /** Flat brand mark for menu rows. */
  Mark: React.ComponentType<{ size: number }>;
  /** Label of the OAuth button; absent for providers that only take credentials. */
  oauthButton?: string;
  credentialsHelp: string;
  helpUrl?: string;
  helpUrlLabel?: string;
  fields: CredentialField[];
  toastConnected: string;
  startOAuth: () => Promise<{ authorize_url: string }>;
  saveCredentials: (fields: Record<string, string>) => Promise<ConnectorListResponse>;
}

/** Display order of the sections, with the providers each one lists. */
export const PROVIDER_GROUPS: Array<{
  category: ProviderCategory;
  providers: ConnectorProvider[];
}> = [
  { category: "hubs", providers: ["huggingface"] },
  { category: "files", providers: ["bitbucket"] },
  { category: "docs", providers: ["notion"] },
  { category: "traces", providers: ["langfuse"] },
];

/** Every dataset connector provider, in display order. */
export const DATASET_PROVIDERS: ConnectorProvider[] = PROVIDER_GROUPS.flatMap((g) => g.providers);

// Bitbucket holds repositories to optimize, not data files, so the import menu skips it.
const REPO_ONLY_PROVIDERS: ReadonlySet<ConnectorProvider> = new Set(["bitbucket"]);

/** The sections of the import menu: every provider that has data files to import. */
export const IMPORT_GROUPS = PROVIDER_GROUPS.map((group) => ({
  ...group,
  providers: group.providers.filter((id) => !REPO_ONLY_PROVIDERS.has(id)),
}));

/**
 * The providers that can import now. A dataset row (the provider's name, no
 * server URL) imports only while it is connected and on. A provider with no
 * dataset row imports when its link status says it is linked: a Mac copy of
 * the web link and a remote connection that serves it make no row. Hugging
 * Face imports public datasets with no link, so it is always listed.
 */
export function importProviders(
  connections: McpConnection[],
  byProvider: (provider: ConnectorProvider) => ConnectorStatus | null,
): Set<ConnectorProvider> {
  const ready = new Set<ConnectorProvider>(["huggingface"]);
  for (const group of IMPORT_GROUPS) {
    for (const id of group.providers) {
      const row = connections.find((c) => !c.server_url && c.name === id);
      if (row ? row.enabled && row.status === "connected" : byProvider(id)?.connected === true)
        ready.add(id);
    }
  }
  return ready;
}

/** Translated heading of one section. */
export function categoryLabel(category: ProviderCategory): string {
  return msg(`connectors.category.${category}`);
}

// Langfuse paints a near-black disc that melts into the dark theme, so it
// gets the same faint ring the black brand-marks avatars use.
const DARK_DISC_RING = "dark:shadow-[inset_0_0_0_1px_rgba(255,255,255,0.1)]";

function LangfuseAvatar({ size }: { size: number }) {
  return <Langfuse.Avatar size={size} className={DARK_DISC_RING} />;
}

const generic = (id: Exclude<ConnectorProvider, "huggingface">, name: string) => ({
  id,
  name,
  toastConnected: formatMsg("connectors.toast.provider_connected", { provider: name }),
  startOAuth: () => startConnectorOAuth(id),
  saveCredentials: (fields: Record<string, string>) => saveConnectorCredentials(id, fields),
});

const secretField = (key: string, label: string, placeholder?: string): CredentialField => ({
  key,
  label,
  placeholder,
  secret: true,
  required: true,
});

/**
 * Resolve the metadata of one provider. Called during render so the strings
 * follow the active locale.
 */
export function providerMeta(id: ConnectorProvider): ProviderMeta {
  switch (id) {
    case "huggingface":
      return {
        id,
        name: msg("connectors.hf.name"),
        Avatar: HuggingFace.Avatar,
        Mark: HuggingFace.Color,
        oauthButton: msg("connectors.hf.oauth_button"),
        credentialsHelp: msg("connectors.hf.token_help"),
        helpUrl: "https://huggingface.co/settings/tokens",
        helpUrlLabel: "huggingface.co/settings/tokens",
        fields: [
          {
            key: "token",
            label: msg("connectors.hf.token_label"),
            placeholder: msg("connectors.hf.token_placeholder"),
            secret: true,
            required: true,
          },
        ],
        toastConnected: msg("connectors.toast.connected"),
        startOAuth: startHuggingFaceOAuth,
        saveCredentials: (fields) => saveHuggingFaceToken(fields.token ?? ""),
      };
    case "github":
      return {
        ...generic(id, msg("connectors.github.name")),
        Avatar: Github.Avatar,
        Mark: Github,
        oauthButton: msg("connectors.github.oauth_button"),
        credentialsHelp: msg("connectors.github.credentials_help"),
        helpUrl: "https://github.com/settings/tokens",
        helpUrlLabel: "github.com/settings/tokens",
        fields: [
          {
            key: "token",
            label: msg("connectors.field.token"),
            placeholder: msg("connectors.field.token_placeholder"),
            secret: true,
            required: true,
          },
        ],
      };
    case "gitlab":
      return {
        ...generic(id, msg("connectors.gitlab.name")),
        Avatar: GitLab.Avatar,
        Mark: GitLab.Mark,
        oauthButton: msg("connectors.gitlab.oauth_button"),
        credentialsHelp: msg("connectors.gitlab.credentials_help"),
        helpUrl: "https://gitlab.com/-/user_settings/personal_access_tokens",
        helpUrlLabel: "gitlab.com/-/user_settings/personal_access_tokens",
        fields: [
          {
            key: "token",
            label: msg("connectors.field.token"),
            placeholder: msg("connectors.field.token_placeholder"),
            secret: true,
            required: true,
          },
        ],
      };
    case "bitbucket":
      return {
        ...generic(id, msg("connectors.bitbucket.name")),
        Avatar: Bitbucket.Avatar,
        Mark: Bitbucket.Mark,
        oauthButton: msg("connectors.bitbucket.oauth_button"),
        credentialsHelp: msg("connectors.bitbucket.credentials_help"),
        fields: [
          {
            key: "token",
            label: msg("connectors.field.token"),
            placeholder: msg("connectors.field.token_placeholder"),
            secret: true,
            required: true,
          },
        ],
      };
    case "notion":
      return {
        ...generic(id, msg("connectors.notion.name")),
        Avatar: Notion.Avatar,
        Mark: Notion,
        oauthButton: msg("connectors.notion.oauth_button"),
        credentialsHelp: msg("connectors.notion.credentials_help"),
        helpUrl: "https://www.notion.so/profile/integrations",
        helpUrlLabel: "notion.so/profile/integrations",
        fields: [
          secretField(
            "token",
            msg("connectors.field.notion_token"),
            msg("connectors.field.notion_token_placeholder"),
          ),
        ],
      };
    case "langfuse":
      return {
        ...generic(id, msg("connectors.langfuse.name")),
        Avatar: LangfuseAvatar,
        Mark: Langfuse.Color,
        credentialsHelp: msg("connectors.langfuse.credentials_help"),
        fields: [
          {
            key: "public_key",
            label: msg("connectors.field.public_key"),
            placeholder: msg("connectors.field.public_key_placeholder"),
            required: true,
          },
          secretField(
            "secret_key",
            msg("connectors.field.secret_key"),
            msg("connectors.field.secret_key_placeholder"),
          ),
          {
            key: "host",
            label: msg("connectors.field.host"),
            placeholder: msg("connectors.field.host_placeholder"),
          },
        ],
      };
  }
}
