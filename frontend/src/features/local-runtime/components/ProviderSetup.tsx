"use client";

/*
 * The Mac app's provider setup, shared by the composer's "Add provider" item
 * and the setup tour's agents stop. The wizard and the list are ported from
 * T3 Code (MIT, T3 Tools Inc.): AddProviderInstanceDialog and
 * WelcomeAgentSetup, in Skynet's components. Sign-in uses the Usage tab's
 * terminal for the CLIs it can connect; the others show their command there.
 */

import * as React from "react";
import { toast } from "react-toastify";
import type { CliProvider } from "@/features/billing";
import { useWait } from "@/shared/hooks/use-wait";
import {
  CliTerminal,
  cancelSetup,
  loadLoginFolders,
  readSetups,
  recheckUpdates,
  subscribeSetups,
} from "@/features/local-usage";
import { msg } from "@/shared/lib/messages";
import { radioNavigationIndex } from "@/shared/lib/radio-navigation";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import {
  rememberLayout,
  useLayoutHint,
  useRememberedCount,
  useSkeletonRows,
} from "@/shared/lib/layout-hint";
import {
  ArrowLeft,
  ArrowRight,
  ArrowSquareOut,
  Check,
  DownloadSimple,
  Plus,
  X,
  GearSix,
  Trash,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { LoadingArea } from "@/shared/ui/loading-area";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Ghost, IconButtonBone, Skeleton } from "@/shared/ui/skeleton";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/shared/ui/primitives/dialog";
import { SearchInput } from "@/shared/ui/search-input";
import { Spinner } from "@/shared/ui/spinner";
import { StatusPill } from "@/shared/ui/status-badge";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { WizardStepper } from "@/shared/ui/wizard-stepper";
import {
  cachedRegistryAgents,
  getLoginMethods,
  preloadRegistryAgents,
  searchRegistryAgents,
  useHostCliProviders,
  useProvidersWait,
  type LoginMethod,
} from "../hooks/use-host-cli-providers";
import { SignInFields, SignInMethodSkeleton } from "./CliSettingsFields";
import { HostLoginTerminal } from "./HostLoginTerminal";
import { SignInMethodSelect } from "./SignInMethodSelect";
import {
  PROVIDERS_CHANGED_EVENT,
  PROVIDER_STATE_LABELS,
  REGISTRY_SEARCH_DEBOUNCE_MS,
  SIGN_IN_STEP,
  WIZARD_STEP_LABELS,
  agentProvider,
  groupProviders,
  providerName,
  providerOptions,
  providerState,
  resolveWizardNavigation,
  searchOnlyProviders,
  wizardSteps,
  type HostCliProvider,
  type RegistryAgent,
  type WizardNavigation,
} from "../lib/add-provider";

type SaveChoice = (id: string, choice: { enabled: boolean; label: string | null }) => Promise<void>;

/** The providers whose sign-in the Usage tab's terminal runs, by their CLI there. */
export const TERMINAL_CLIS: Readonly<Record<string, CliProvider>> = {
  "claude-code": "claude",
  "codex-cli": "codex",
  antigravity: "antigravity",
};

export function announceChange() {
  window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
}

export function Mark({ provider, size = 20 }: { provider: HostCliProvider; size?: number }) {
  return <ProviderLogo slug={provider.id} size={size} />;
}

function ExternalLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-1 text-xs text-primary underline-offset-4 hover:underline"
    >
      {children}
      <ArrowSquareOut aria-hidden className="size-3" />
    </a>
  );
}

/** The app's docs link: an icon with a tooltip whose arrow moves out on hover, as in Settings. */
export function DocsLink({ href, name }: { href: string; name: string }) {
  const label = msg("local_providers.wizard.docs_named", { name });
  return (
    <TooltipButton tooltip={label} side="top">
      <Button
        variant="ghost"
        size="icon-sm"
        className="text-muted-foreground hover:text-foreground"
        asChild
        aria-label={label}
      >
        <a href={href} target="_blank" rel="noopener noreferrer">
          <ArrowSquareOut
            aria-hidden
            className="size-3.5 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5"
          />
        </a>
      </Button>
    </TooltipButton>
  );
}

/**
 * The "Add provider" wizard body: Provider, then Sign in. With `initial` it
 * opens that provider on Sign in. The caller frames it: a dialog, or the
 * tour's card.
 */
export function AddProviderWizard({
  providers,
  initial,
  save,
  onDone,
  onCancel,
}: {
  providers: readonly HostCliProvider[];
  initial?: HostCliProvider;
  save: SaveChoice;
  /** Gets the id of the provider that was saved. */
  onDone: (id: string) => void;
  onCancel: () => void;
}) {
  const [selected, setSelected] = React.useState<HostCliProvider | null>(initial ?? null);
  const [step, setStep] = React.useState(initial ? SIGN_IN_STEP : 0);
  // The stepper opens only the steps already visited; Next moves forward.
  const [furthest, setFurthest] = React.useState(step);
  const goTo = (next: number) => {
    setStep(next);
    setFurthest((f) => Math.max(f, next));
  };
  const rtl = getActiveDir() === "rtl";
  const BackArrow = rtl ? ArrowRight : ArrowLeft;
  const NextArrow = rtl ? ArrowLeft : ArrowRight;
  const [attempted, setAttempted] = React.useState(false);
  const [error, setError] = React.useState<WizardNavigation | null>(null);
  const [saving, setSaving] = React.useState(false);
  // A provider that offers a sign-in is added only once it is signed in; one with none is ready at once.
  const [hostReady, setHostReady] = React.useState<string | null>(null);
  // Installs this wizard ran; the provider list loads again only after the wizard closes.
  const [installed, setInstalled] = React.useState<ReadonlySet<string>>(() => new Set());
  // The provider whose install terminal stays open, so its done line shows before Sign in.
  const [installView, setInstallView] = React.useState<string | null>(null);
  const needsInstall = (provider: HostCliProvider) =>
    !provider.installed &&
    !installed.has(provider.id) &&
    (provider.install_command !== null || provider.kind === "acp");
  const setups = React.useSyncExternalStore(subscribeSetups, readSetups, readSetups);
  const terminalCli = selected ? TERMINAL_CLIS[selected.id] : undefined;
  const signedIn = selected
    ? hostReady === selected.id ||
      (terminalCli !== undefined && setups[terminalCli].folder === "signed_in")
    : false;
  const editing = initial !== undefined;
  const steps = wizardSteps();
  const options = providerOptions(providers);
  const lastStep = steps.length - 1;

  const navigate = (requested: number) => {
    const result = resolveWizardNavigation(step, requested, steps.length, {
      step: 0,
      error: selected ? null : "local_providers.wizard.pick_provider",
    });
    if (result.kind === "blocked") {
      setAttempted(true);
      setError(result);
    } else {
      setError(null);
    }
    goTo(result.step);
  };

  const choose = (provider: HostCliProvider) => {
    setSelected(provider);
    setAttempted(false);
    setError(null);
  };

  const submit = async () => {
    setAttempted(true);
    if (!selected || saving) return;
    setSaving(true);
    try {
      // The wizard asks for no label; a label saved before stays.
      await save(selected.id, {
        enabled: true,
        label: selected.label,
      });
      announceChange();
    } catch {
      setSaving(false);
      toast.error(msg("local_providers.wizard.save_failed"));
      return;
    }
    setSaving(false);
    toast.success(
      msg(editing ? "local_providers.wizard.saved" : "local_providers.wizard.added", {
        name: providerName(selected),
      }),
    );
    onDone(selected.id);
  };

  // One radio takes Tab (the chosen one, else the first); the arrows move
  // the choice, as in a native radio group.
  const focusIndex = Math.max(
    0,
    options.findIndex((p) => p.id === selected?.id),
  );
  const onRadioKey = (index: number, event: React.KeyboardEvent<HTMLButtonElement>) => {
    const next = radioNavigationIndex(event.key, index, options.length, rtl);
    const provider = next === null ? undefined : options[next];
    if (next === null || !provider) return;
    event.preventDefault();
    choose(provider);
    event.currentTarget
      .closest('[role="radiogroup"]')
      ?.querySelectorAll<HTMLButtonElement>('[role="radio"]')
      [next]?.focus();
  };

  const radio = (provider: HostCliProvider, index: number) => {
    const on = selected?.id === provider.id;
    const install = needsInstall(provider);
    const installLabel = msg("local_providers.install.button", { name: provider.name });
    return (
      <div key={provider.id} className="relative flex">
        <button
          type="button"
          role="radio"
          aria-checked={on}
          tabIndex={index === focusIndex ? 0 : -1}
          onKeyDown={(event) => onRadioKey(index, event)}
          onClick={() => choose(provider)}
          className={cn(
            "flex min-h-11 flex-1 items-center gap-2.5 rounded-lg border px-3 py-2 text-start text-sm transition-colors",
            install && "pe-10",
            "focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40",
            on ? "border-primary bg-primary-fill/10" : "border-border hover:bg-accent/60",
          )}
        >
          <Mark provider={provider} />
          <span className="min-w-0 flex-1 truncate font-medium rtl:text-right" dir="ltr">
            {provider.name}
          </span>
        </button>
        {install && (
          // A sibling of the radio, not inside it: a radio may not hold a button.
          <span className="absolute inset-y-0 end-1.5 flex items-center">
            <TooltipButton tooltip={installLabel} side="top">
              <Button
                variant="ghost"
                size="icon-sm"
                className="text-muted-foreground hover:text-foreground"
                aria-label={installLabel}
                onClick={() => {
                  choose(provider);
                  goTo(SIGN_IN_STEP);
                }}
              >
                <DownloadSimple aria-hidden className="size-3.5 group-hover/btn:translate-y-0.5" />
              </Button>
            </TooltipButton>
          </span>
        )}
      </div>
    );
  };

  const stepError =
    attempted && error?.kind === "blocked" && error.step === step ? error.error : null;

  return (
    <div className="flex flex-col gap-4">
      <WizardStepper
        steps={steps.map((id) => ({ id, label: msg(WIZARD_STEP_LABELS[id]) }))}
        step={step}
        maxReachableStep={furthest}
        validateStep={(i) => (i === 0 ? selected !== null : true)}
        // An edit keeps its provider, so its Provider step stays closed.
        onSelect={(i) => (editing && i === 0 ? undefined : navigate(i))}
        locked={saving}
      />

      {step === 0 && (
        <div className="flex flex-col gap-2">
          <div id="add-provider-pick" className="text-sm font-medium">
            {msg("local_providers.wizard.step.provider")}
          </div>
          <div
            role="radiogroup"
            aria-labelledby="add-provider-pick"
            className="grid grid-cols-[repeat(auto-fill,minmax(10rem,1fr))] gap-2"
          >
            {options.map(radio)}
          </div>
          <div className="flex items-center gap-3 text-xs text-muted-foreground">
            <div aria-hidden className="flex-1 border-t border-border/70" />
            <span>{msg("local_providers.wizard.registry_divider")}</span>
            <div aria-hidden className="flex-1 border-t border-border/70" />
          </div>
          <RegistrySearch
            providers={providers}
            selectedId={selected?.id ?? null}
            onAdd={(provider) => {
              choose(provider);
              goTo(SIGN_IN_STEP);
            }}
          />
          {stepError && (
            <p role="alert" className="text-xs text-destructive">
              {msg(stepError)}
            </p>
          )}
        </div>
      )}

      {step === SIGN_IN_STEP && selected && (
        <div className="flex flex-col gap-3">
          <div className="flex items-center gap-2.5">
            <Mark provider={selected} />
            <span className="min-w-0 truncate text-sm font-medium" dir="ltr">
              {providerName(selected)}
            </span>
            {selected.install_url && (
              <span className="ms-auto shrink-0">
                <DocsLink href={selected.install_url} name={selected.name} />
              </span>
            )}
          </div>
          {needsInstall(selected) || installView === selected.id ? (
            <>
              <HostLoginTerminal
                key={`install-${selected.id}`}
                provider={selected}
                kind="install"
                onReady={() => {
                  setInstalled((ids) => new Set(ids).add(selected.id));
                  setInstallView(selected.id);
                  announceChange();
                  void recheckUpdates();
                }}
              />
              {installed.has(selected.id) && (
                <Button
                  variant="ghost"
                  size="sm"
                  className="self-end"
                  onClick={() => setInstallView(null)}
                >
                  {msg("local_providers.install.next")}
                  <NextArrow className="size-3.5" aria-hidden />
                </Button>
              )}
            </>
          ) : (
            <SignInStep provider={selected} onReady={() => setHostReady(selected.id)} />
          )}
        </div>
      )}

      <div className="flex items-center gap-2">
        {step === 0 || (editing && step === SIGN_IN_STEP) ? (
          <Button
            variant="plain"
            size="icon"
            className="-ms-2"
            aria-label={msg("local_providers.wizard.cancel")}
            disabled={saving}
            onClick={onCancel}
          >
            <X className="size-4" aria-hidden />
          </Button>
        ) : (
          <Button
            variant="plain"
            size="icon"
            aria-label={msg("local_providers.wizard.back")}
            disabled={saving}
            onClick={() => navigate(step - 1)}
          >
            <BackArrow
              className="size-4 group-hover/btn:-translate-x-0.5 rtl:group-hover/btn:translate-x-0.5"
              aria-hidden
            />
          </Button>
        )}
        {step >= lastStep ? (
          <Button
            size="icon"
            className="ms-auto"
            aria-label={msg(
              saving
                ? "local_providers.wizard.adding"
                : editing
                  ? "local_providers.wizard.save"
                  : "local_providers.wizard.add",
            )}
            disabled={saving || (!editing && !signedIn)}
            onClick={() => void submit()}
          >
            {editing ? (
              <Check className="size-4" aria-hidden />
            ) : (
              <Plus className="size-4" aria-hidden />
            )}
          </Button>
        ) : (
          <Button
            size="icon"
            className="ms-auto"
            aria-label={msg("local_providers.wizard.next")}
            onClick={() => navigate(step + 1)}
          >
            <NextArrow className="size-4" aria-hidden />
          </Button>
        )}
      </div>
    </div>
  );
}

/** Remembers whether the provider last had more than one sign-in method. */
export const signInMethodsKey = (id: string) => `cli-sign-in-methods:${id}`;

type LoginMethods = { methods: LoginMethod[]; default: string | null };

/**
 * The Sign in step, the one sign-in of every screen: the method when there is
 * more than one, then its terminal. A CLI the Usage tab's terminal connects
 * signs in there. Any other provider, also an ACP registry agent and an added
 * account (`<provider id>@<account id>`), runs its own sign-in in the same frame.
 */
export function SignInStep({
  provider,
  onReady,
}: {
  provider: HostCliProvider;
  onReady: () => void;
}) {
  if (provider.id === "antigravity") {
    return (
      <SignInFields provider={provider} onReady={onReady}>
        <CliTerminal clis={["antigravity"]} />
      </SignInFields>
    );
  }
  return <MethodSignIn key={provider.id} provider={provider} onReady={onReady} />;
}

function MethodSignIn({ provider, onReady }: { provider: HostCliProvider; onReady: () => void }) {
  const cli = TERMINAL_CLIS[provider.id];
  const [offer, setOffer] = React.useState<LoginMethods | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [picked, setPicked] = React.useState<string | null>(null);
  const layoutKey = signInMethodsKey(provider.id);
  const hadMethods = useLayoutHint<boolean>(layoutKey) === true;
  React.useEffect(() => {
    let active = true;
    getLoginMethods(provider.id).then(
      (next) => {
        if (!active) return;
        setOffer(next);
        rememberLayout(layoutKey, next.methods.length > 1);
      },
      // With no answer the provider signs in with its own default, as with one method.
      () => {
        if (!active) return;
        setFailed(true);
        setOffer({ methods: [], default: null });
      },
    );
    return () => {
      active = false;
    };
  }, [provider.id, layoutKey]);
  const wait = useWait({
    key: "cli-sign-in-methods",
    active: !offer,
    subject: provider.id,
    failed,
  });
  const methods = offer && offer.methods.length > 1 ? offer.methods : null;
  const method =
    methods?.find((each) => each.id === (picked ?? offer?.default)) ?? methods?.[0] ?? null;
  const inShell = method ? method.terminal === "host" : !cli;
  return (
    <div className="flex flex-col gap-3">
      {!offer && hadMethods && (
        <LoadingArea wait={wait}>
          <SkeletonStatus>
            <SignInMethodSkeleton />
          </SkeletonStatus>
        </LoadingArea>
      )}
      {methods && method && (
        <SignInMethodSelect
          value={method.id}
          methods={methods}
          translated={provider.kind !== "acp"}
          onChange={(next) => {
            // The shell's sign-in stops when its terminal unmounts; the other one runs in a store.
            if (cli) void cancelSetup(cli);
            setPicked(next);
          }}
        />
      )}
      {cli && !inShell ? (
        <CliTerminal clis={[cli]} />
      ) : (
        <HostLoginTerminal
          // Only a pick starts a new terminal; the answer about the methods must not stop a sign-in.
          key={picked}
          // The provider's command is its default method's, so another method shows only the name.
          provider={
            method && method.id !== offer?.default ? { ...provider, login_command: null } : provider
          }
          method={method?.id ?? null}
          onReady={() => {
            if (cli) void loadLoginFolders(true, [cli]);
            onReady();
          }}
        />
      )}
    </div>
  );
}

/**
 * The sign-in of one provider by its id, for a view that has no provider list.
 * A provider that is not on this Mac installs first, in the same frame.
 */
export function ProviderSignIn({ id, onReady }: { id: string; onReady: () => void }) {
  const { providers, error, reload } = useHostCliProviders();
  const wait = useProvidersWait(!providers && !error, error);
  const provider = providers?.find((each) => each.id === id);
  if (!provider) {
    return error ? (
      <InlineErrorRow message={msg("local_providers.load_failed")} />
    ) : (
      <div className="flex items-center gap-3">
        <span role="status" className="shrink-0">
          <Spinner size="sm" />
          <span className="sr-only">{msg("local_providers.loading")}</span>
        </span>
        <WaitProgress wait={wait} label={msg("local_providers.loading")} />
      </div>
    );
  }
  if (providerState(provider) === "install") {
    return (
      <HostLoginTerminal
        key={`install-${id}`}
        provider={provider}
        kind="install"
        onReady={() => {
          announceChange();
          reload();
        }}
      />
    );
  }
  return (
    <SignInStep
      provider={provider}
      onReady={() => {
        announceChange();
        onReady();
      }}
    />
  );
}

/** The bones of one row of `RegistrySearch`, inside its list item. */
function RegistryRowSkeleton() {
  return (
    <div className="flex items-center gap-2.5 py-2">
      <Skeleton width={20} height={20} containerClassName="shrink-0 leading-none" />
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium">
          <Skeleton width={112} />
        </p>
        <p className="text-xs">
          <Skeleton width="70%" />
        </p>
      </div>
      <IconButtonBone />
    </div>
  );
}

/**
 * T3's registry search: debounced, with its loading, empty and error states.
 * The CLIs outside the top list come first, matched by name on this side:
 * the backend registry hides the agents Skynet runs with its own adapters.
 */
function RegistrySearch({
  providers,
  selectedId,
  onAdd,
}: {
  providers: readonly HostCliProvider[];
  selectedId: string | null;
  onAdd: (provider: HostCliProvider) => void;
}) {
  const [query, setQuery] = React.useState("");
  const [agents, setAgents] = React.useState<RegistryAgent[] | null>(() =>
    cachedRegistryAgents(""),
  );
  // The agents are of an older query until the answer to this one is here.
  const [stale, setStale] = React.useState(agents === null);
  const [failed, setFailed] = React.useState(false);
  const [tries, setTries] = React.useState(0);
  React.useEffect(() => {
    let active = true;
    const q = query.trim();
    const cached = cachedRegistryAgents(q);
    if (cached) setAgents(cached);
    setStale(!cached);
    setFailed(false);
    // Only typed searches wait for the debounce; the first page loads at once.
    const timer = setTimeout(
      () => {
        searchRegistryAgents(q)
          .then((rows) => {
            if (!active) return;
            setAgents(rows);
            setStale(false);
          })
          .catch(() => {
            if (!active || cached) return;
            setAgents(null);
            setStale(false);
            setFailed(true);
          });
      },
      q ? REGISTRY_SEARCH_DEBOUNCE_MS : 0,
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [query, tries]);
  const wait = useWait({
    key: query.trim() ? "registry-search" : "registry-list",
    active: stale,
    subject: `${tries}:${query}`,
    failed,
  });
  const clis = searchOnlyProviders(providers, query);
  // A listed agent's own row keeps the label the user saved.
  const rows: HostCliProvider[] = [
    ...clis,
    ...(agents ?? [])
      .filter((agent) => !clis.some((p) => p.id === agent.id))
      .map((agent) => providers.find((p) => p.id === agent.id) ?? agentProvider(agent)),
  ];
  const added = (row: HostCliProvider) => row.kind === "acp" && row.added;
  const failure = (
    <>
      {msg("local_providers.registry.failed")}
      <Button variant="ghost" size="xs" onClick={() => setTries((n) => n + 1)}>
        {msg("local_providers.retry")}
      </Button>
    </>
  );
  return (
    <div className="flex flex-col gap-2">
      <SearchInput
        type="search"
        onClear={() => setQuery("")}
        aria-label={msg("local_providers.registry.search")}
        placeholder={msg("local_providers.registry.search")}
        value={query}
        onChange={(event) => setQuery(event.target.value)}
      />
      {/* A fixed height: the box keeps its size while it searches, so the dialog does not jump. */}
      <div className="relative flex h-56 flex-col">
        {rows.length > 0 ? (
          <ul
            className="flex min-h-0 flex-1 flex-col divide-y divide-border/60 overflow-y-auto"
            aria-busy={stale}
          >
            {rows.map((row, index) => (
              <li
                key={row.id}
                className={cn(
                  "flex items-center gap-2.5 py-2 transition-opacity duration-150 motion-reduce:transition-none",
                  // The CLIs of this Mac come first and match the query at once.
                  stale && index >= clis.length && "opacity-60",
                )}
              >
                <Mark provider={row} />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium rtl:text-right" dir="ltr">
                    {row.name}
                  </p>
                  {row.description && (
                    <p className="truncate text-xs text-muted-foreground rtl:text-right" dir="auto">
                      {row.description}
                    </p>
                  )}
                </div>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  className="shrink-0 text-muted-foreground hover:text-foreground"
                  disabled={added(row) || selectedId === row.id}
                  aria-label={
                    added(row)
                      ? msg("local_providers.registry.added")
                      : msg("local_providers.registry.add_named", { name: row.name })
                  }
                  onClick={() => onAdd(row)}
                >
                  {added(row) ? (
                    <Check className="size-4" aria-hidden />
                  ) : (
                    <Plus className="size-4" aria-hidden />
                  )}
                </Button>
              </li>
            ))}
            {stale && !agents?.length && (
              <li>
                <SkeletonStatus label={msg("local_providers.registry.searching")}>
                  <RegistryRowSkeleton />
                </SkeletonStatus>
              </li>
            )}
            {failed && (
              <li role="alert" className="flex items-center gap-2 py-2 text-xs text-destructive">
                {failure}
              </li>
            )}
          </ul>
        ) : failed ? (
          <div role="alert" className="m-auto flex items-center gap-2 text-xs text-destructive">
            {failure}
          </div>
        ) : stale ? (
          <SkeletonStatus
            label={msg("local_providers.registry.searching")}
            className="overflow-hidden"
          >
            <div className="flex flex-col divide-y divide-border/60">
              {/* As many rows as the box can show. */}
              {Array.from({ length: 4 }, (_, row) => (
                <RegistryRowSkeleton key={row} />
              ))}
            </div>
          </SkeletonStatus>
        ) : (
          <div role="status" className="m-auto text-center text-sm">
            <p>{msg("local_providers.registry.empty")}</p>
            <p className="mt-1 text-xs text-muted-foreground">
              {msg("local_providers.registry.empty_hint")}
            </p>
          </div>
        )}
        <WaitProgress floating wait={wait} label={msg("local_providers.registry.searching")} />
      </div>
    </div>
  );
}

/**
 * The composer's "Add provider" dialog (Mac app only). It loads the provider
 * list and the registry's first page when the composer mounts, and opens only
 * once the list is there, so it opens complete, with no loading state. Each
 * open loads a fresh list behind the one it shows. The content mounts on each
 * open, so the wizard starts fresh.
 */
export function AddProviderDialog({
  open,
  onOpenChange,
  onAdded,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Gets the id of the added provider; a dialog that closes without one does not call it. */
  onAdded?: (id: string) => void;
}) {
  const { providers, error, reload, save } = useHostCliProviders();
  React.useEffect(preloadRegistryAgents, []);
  React.useEffect(() => {
    if (open) reload();
  }, [open, reload]);
  return (
    <Dialog open={open && (providers !== null || error)} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[min(36rem,92vw)]" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle className="sr-only">{msg("local_providers.wizard.title")}</DialogTitle>
        </DialogHeader>
        <ProviderBody providers={providers} error={error} reload={reload}>
          {(rows) => (
            <AddProviderWizard
              providers={rows}
              save={save}
              onDone={(id) => {
                onAdded?.(id);
                onOpenChange(false);
              }}
              onCancel={() => onOpenChange(false)}
            />
          )}
        </ProviderBody>
      </DialogContent>
    </Dialog>
  );
}

const PROVIDERS_LAYOUT_KEY = "local-providers";

/** The bones of `ProviderSetupList`'s rows and its add button. */
function ProviderListSkeleton() {
  const rows = useSkeletonRows(PROVIDERS_LAYOUT_KEY, 53, 3);
  return (
    <SkeletonStatus label={msg("local_providers.loading")}>
      <div className="flex flex-col gap-2">
        <ul className="flex flex-col divide-y divide-border/60">
          {Array.from({ length: rows }, (_, row) => (
            <li key={row} className="flex items-center gap-2.5 py-2">
              <Skeleton width={20} height={20} containerClassName="shrink-0 leading-none" />
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium">
                  <Skeleton width={96} />
                </p>
                <p className="text-xs">
                  <Skeleton width={64} />
                </p>
              </div>
              <Ghost>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  tabIndex={-1}
                  aria-label={msg("local_providers.configure")}
                >
                  <GearSix className="size-4" aria-hidden />
                </Button>
              </Ghost>
            </li>
          ))}
        </ul>
        <Ghost>
          <Button
            variant="ghost"
            size="icon-sm"
            className="self-end text-muted-foreground hover:text-foreground"
            aria-label={msg("local_providers.add")}
            tabIndex={-1}
          >
            <Plus className="size-4" aria-hidden />
          </Button>
        </Ghost>
      </div>
    </SkeletonStatus>
  );
}

/** The list's loading and error states; the children render once it loads. */
function ProviderBody({
  providers,
  error,
  reload,
  children,
}: {
  providers: HostCliProvider[] | null;
  error: boolean;
  reload: () => void;
  children: (providers: HostCliProvider[]) => React.ReactNode;
}) {
  const wait = useProvidersWait(!providers && !error, error);
  // A failed load must not take the last list, or a wizard that is open on it, away.
  return (
    <>
      {error && (
        <div role="alert" className="flex items-center gap-2 text-sm text-destructive">
          {msg("local_providers.load_failed")}
          <Button variant="ghost" size="xs" onClick={reload}>
            {msg("local_providers.retry")}
          </Button>
        </div>
      )}
      {providers
        ? children(providers)
        : !error && (
            <LoadingArea wait={wait}>
              <ProviderListSkeleton />
            </LoadingArea>
          )}
    </>
  );
}

/**
 * The setup tour's agents list, T3's welcome agent setup: Claude Code, Codex
 * and Antigravity first, then the other CLIs on this Mac and the added
 * agents. Each row opens the wizard to configure its provider; "Add
 * provider" opens it to add one.
 */
export function ProviderSetupList() {
  const { providers, error, reload, save, remove } = useHostCliProviders();
  const listed = providers ? groupProviders(providers) : null;
  useRememberedCount(
    PROVIDERS_LAYOUT_KEY,
    listed ? listed.firstClass.length + listed.found.length : null,
  );
  const [wizard, setWizard] = React.useState<{ initial?: HostCliProvider } | null>(null);
  // Every row locks during a removal, so the wizard cannot open on a provider that goes away.
  const [busy, setBusy] = React.useState(false);

  const drop = async (provider: HostCliProvider) => {
    setBusy(true);
    try {
      await remove(provider.id);
      announceChange();
    } catch {
      toast.error(msg("local_providers.wizard.save_failed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <ProviderBody providers={providers} error={error} reload={reload}>
      {(rows) => {
        if (wizard) {
          return (
            <AddProviderWizard
              providers={rows}
              initial={wizard.initial}
              save={save}
              onDone={() => setWizard(null)}
              onCancel={() => setWizard(null)}
            />
          );
        }
        const groups = groupProviders(rows);
        const shown = [...groups.firstClass, ...groups.found];
        return (
          <div className="flex flex-col gap-2">
            <ul className="flex flex-col divide-y divide-border/60">
              {shown.map((provider) => {
                const state = providerState(provider);
                return (
                  <li key={provider.id} className="flex items-center gap-2.5 py-2">
                    <Mark provider={provider} />
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-medium rtl:text-right" dir="auto">
                        {providerName(provider)}
                      </p>
                      <StatusPill tone={state === "ready" ? "success" : "cancelled"}>
                        {state === "install" && provider.install_url ? (
                          <ExternalLink href={provider.install_url}>
                            {msg(PROVIDER_STATE_LABELS[state])}
                          </ExternalLink>
                        ) : (
                          msg(PROVIDER_STATE_LABELS[state])
                        )}
                      </StatusPill>
                    </div>
                    <TooltipButton tooltip={msg("local_providers.configure")} side="top">
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        className="text-muted-foreground hover:text-foreground"
                        disabled={busy}
                        aria-label={msg("local_providers.configure_named", {
                          name: providerName(provider),
                        })}
                        onClick={() => setWizard({ initial: provider })}
                      >
                        <GearSix className="size-4" aria-hidden />
                      </Button>
                    </TooltipButton>
                    {provider.kind === "acp" && (
                      <TooltipButton tooltip={msg("local_providers.remove")} side="top">
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          className="text-muted-foreground hover:text-foreground"
                          disabled={busy}
                          aria-label={msg("local_providers.remove_named", {
                            name: providerName(provider),
                          })}
                          onClick={() => void drop(provider)}
                        >
                          <Trash className="size-4 group-hover/btn:scale-110" aria-hidden />
                        </Button>
                      </TooltipButton>
                    )}
                  </li>
                );
              })}
            </ul>
            <TooltipButton tooltip={msg("local_providers.add")} side="top">
              <Button
                variant="ghost"
                size="icon-sm"
                className="self-end text-muted-foreground hover:text-foreground"
                aria-label={msg("local_providers.add")}
                onClick={() => setWizard({})}
              >
                <Plus className="size-4" aria-hidden />
              </Button>
            </TooltipButton>
          </div>
        );
      }}
    </ProviderBody>
  );
}
