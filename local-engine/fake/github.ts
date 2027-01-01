/**
 * A GitHub for tests. A fake `gh` gives T3 a token that is not one, and the address of a Unix socket for the API.
 * A fake `ssh` runs Git's own server on a local bare repository. So nothing goes to the network.
 * A script in place of a CLI answers T3's question for a title and a text.
 */
import { execFileSync } from "node:child_process";
import { chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { delimiter, join } from "node:path";
import type { SidecarOptions } from "../src/sidecar.ts";
import { fakeIssues } from "./github-issues.ts";
import { fakePulls } from "./github-pulls.ts";

export interface FakePull {
  number: number;
  title: string;
  body: string;
  head: string;
  base: string;
  /** The true head commit, for a test that checks it out. */
  commit?: string;
}

function withWriter(settings: Record<string, unknown>, binaryPath: string) {
  return {
    ...settings,
    textGenerationModelSelection: { instanceId: "skynet_writer", model: "claude-sonnet-5" },
    providerInstances: { ...(settings["providerInstances"] as object), skynet_writer: { driver: "claudeAgent", enabled: true, config: { binaryPath } } },
  };
}

export async function startFakeGitHub(base: string, options: SidecarOptions) {
  const bin = join(base, "bin");
  const repositories = join(base, "github");
  const socket = join(base, "gh.sock");
  mkdirSync(bin);
  mkdirSync(repositories);
  const script = (name: string, text: string) => {
    writeFileSync(join(bin, name), `#!/bin/sh\n${text}\n`);
    chmodSync(join(bin, name), 0o755);
  };
  script(
    "gh",
    `case "$*" in
  "config get http_unix_socket"*) echo "${socket}" ;;
  "config get user"*) echo tester ;;
  "auth token"*) echo not-a-token ;;
  "auth status --json hosts"*) echo '{"hosts":{"github.com":[{"state":"success","active":true,"host":"github.com","login":"tester"}]}}' ;;
  "--version"*|"version"*) echo "gh version 2.80.0 (2026-01-01)" ;;
  *) echo "fake gh: $*" >&2; exit 1 ;;
esac`,
  );
  // The last argument is Git's command, for example `git-receive-pack 'acme/demo.git'`.
  script("fake-ssh", `for last; do :; done\ncd "${repositories}" && eval "$last"`);
  script(
    "fake-writer",
    `case "$*" in
  *--json-schema*'"stops"'*) cat > "${join(base, "guide-prompt")}"; pwd > "${join(base, "guide-folder")}"; cp a.txt "${join(base, "guide-copy")}"; cat "${join(base, "guide-answer")}" ;;
  *--json-schema*) cat > /dev/null; echo '{"type":"result","structured_output":{"title":"A title","body":"A text"}}' ;;
  --version) echo "2.9.0 (Claude Code)" ;;
  *) exit 1 ;;
esac`,
  );
  writeFileSync(join(options.env["HOME"]!, ".gitconfig"), `[core]\n\tsshCommand = ${join(bin, "fake-ssh")}\n`);

  const pulls: FakePull[] = [];
  const requests: string[] = [];
  const unknown: string[] = [];
  const stars = new Set<string>();
  /** The app's sign-in page: the app ids that asked, and the next answer to a question for the token. */
  const signIn = { clients: [] as (string | null)[], answer: { error: "authorization_pending" } as Record<string, unknown> };
  const issues = fakeIssues();
  const reviews = fakePulls();
  const repository = (name: string) => ({
    id: 1, node_id: "R_1", name, full_name: `acme/${name}`, private: false, fork: false, default_branch: "main",
    html_url: `https://github.com/acme/${name}`, clone_url: `https://github.com/acme/${name}.git`, ssh_url: `git@github.com:acme/${name}.git`,
    owner: { login: "acme", id: 1, type: "Organization" }, permissions: { admin: true, push: true, pull: true },
  });
  const toPull = (name: string, pull: FakePull) => ({
    id: pull.number, node_id: `PR_${pull.number}`, number: pull.number, title: pull.title, body: pull.body, state: "open", draft: false, merged: false, merged_at: null, closed_at: null,
    html_url: `https://github.com/acme/${name}/pull/${pull.number}`, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
    user: { login: "tester", id: 2, type: "User" }, labels: [], assignees: [], requested_reviewers: [],
    head: { ref: pull.head, sha: pull.commit ?? "0".repeat(40), label: `acme:${pull.head}`, user: { login: "acme" }, repo: repository(name) },
    base: { ref: pull.base, sha: "0".repeat(40), label: `acme:${pull.base}`, user: { login: "acme" }, repo: repository(name) },
  });
  const toNode = (name: string, pull: FakePull) => ({
    number: pull.number, title: pull.title, url: `https://github.com/acme/${name}/pull/${pull.number}`, baseRefName: pull.base, headRefName: pull.head, headRefOid: pull.commit ?? "0".repeat(40),
    state: "OPEN", isDraft: false, mergedAt: null, closedAt: null, updatedAt: "2026-01-01T00:00:00Z", isCrossRepository: false,
    headRepository: { name, nameWithOwner: `acme/${name}` }, headRepositoryOwner: { __typename: "Organization", login: "acme" },
  });
  const server = createServer((request, response) => {
    let text = "";
    request.on("data", (part) => (text += part));
    request.on("end", () => {
      const url = new URL(request.url!, "http://api.github.com");
      requests.push(`${request.method} ${url.pathname}`);
      const answer = (status: number, body: unknown) => response.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(body));
      if (url.pathname === "/graphql") {
        const { operationName, variables, query } = JSON.parse(text) as { operationName: string; variables: Record<string, unknown>; query: string };
        const issue = issues.graphql(operationName, variables);
        if (issue) return answer(200, issue);
        const review = reviews.graphql(operationName, variables, query);
        if (review) return answer(200, review);
        // T3 numbers the variables of each question in a batch: `_0_head`, `_1_head`.
        const data: Record<string, unknown> = { rateLimit: { cost: 1 } };
        for (const [key, value] of Object.entries(variables)) {
          const question = /^(_\d+_)head$/.exec(key);
          if (question) data[`${question[1]}repository`] = { pullRequests: { nodes: pulls.filter((pull) => pull.head === value).map((pull) => toNode(String(variables[`${question[1]}name`]), pull)) } };
        }
        if (operationName === "PullRequestsByHead") return answer(200, { data });
        if (operationName === "PullRequestByNumber") {
          const found = pulls.find((pull) => pull.number === variables["number"]);
          return answer(200, { data: { repository: { pullRequest: found ? toNode(String(variables["name"]), found) : null } } });
        }
      }
      if (url.pathname.startsWith("/login/")) {
        signIn.clients.push(new URLSearchParams(text).get("client_id"));
        return answer(200, url.pathname === "/login/device/code" ? { device_code: "d", user_code: "ABCD-1234", verification_uri: "https://github.com/login/device", expires_in: 900, interval: 1 } : signIn.answer);
      }
      const [, name, rest] = /^\/repos\/acme\/([^/]+)(\/.*)?$/.exec(url.pathname) ?? [];
      if (url.pathname === "/orgs/acme/repos" && request.method === "POST") {
        const { name: made } = JSON.parse(text) as { name: string };
        execFileSync("git", ["init", "-q", "--bare", "-b", "main", join(repositories, "acme", `${made}.git`)]);
        return answer(201, repository(made));
      }
      if (url.pathname === "/user") return answer(200, { login: "tester", id: 2, type: "User" });
      if (url.pathname === "/user/installations") return answer(200, { total_count: 1, installations: [{ id: 1, repository_selection: "all", account: { login: "acme" } }] });
      if (url.pathname.startsWith("/user/starred/")) {
        if (request.method === "PUT") stars.add(url.pathname);
        return stars.has(url.pathname) ? void response.writeHead(204).end() : answer(404, { message: "Not Found" });
      }
      if (name && !rest) return answer(200, repository(name));
      const review = name && rest ? reviews.rest(request.method!, name, rest, text, request.headers.accept ?? "", url.searchParams) : undefined;
      if (typeof review === "string") return void response.writeHead(200, { "content-type": "text/plain" }).end(review);
      if (typeof review === "number") return answer(review, { message: "Refused" });
      if (review) return answer(200, review);
      if (name && rest === "/pulls" && request.method === "POST") {
        const { title, body, head, base: target } = JSON.parse(text) as Omit<FakePull, "number">;
        const pull = { number: 100 + pulls.length, title, body, head, base: target };
        pulls.push(pull);
        return answer(201, toPull(name, pull));
      }
      if (name && rest === "/pulls") {
        const head = url.searchParams.get("head")?.split(":").at(-1);
        return answer(200, pulls.filter((pull) => !head || pull.head === head).map((pull) => toPull(name, pull)));
      }
      const pull = pulls.find((entry) => rest === `/pulls/${entry.number}`);
      if (name && pull) return answer(200, toPull(name, pull));
      const written = name && rest ? issues.rest(request.method!, name, rest, text) : undefined;
      if (written) return answer(request.method === "POST" ? 201 : 200, written);
      unknown.push(`${request.method} ${request.url} ${text}`);
      return answer(404, { message: "Not Found" });
    });
  });
  await new Promise<void>((resolve) => server.listen(socket, resolve));
  return {
    options: { ...options, initialSettings: withWriter(options.initialSettings ?? {}, join(bin, "fake-writer")), env: { ...options.env, PATH: `${bin}${delimiter}${options.env["PATH"]}` } },
    repositories,
    pulls,
    issues,
    reviews,
    requests,
    unknown,
    signIn,
    stop: () => void server.close(),
  };
}
