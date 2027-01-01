# Skynet's own copy of the T3 Connect relay

T3 Connect gives a computer a public address. Skynet needs it for five things:

- a phone away from home,
- guest links,
- webhooks from outside,
- apps in the cloud that use the chats over MCP,
- a connection to another computer of the account by sign-in alone.

**State: off.** Nobody deployed a relay. The code is ready, and the tests run it against T3's real relay code on
127.0.0.1. Clerk, Cloudflare, PlanetScale and the mail are fakes there. Nothing ran on the live services.

T3's own relay is not an option. It accepts only the sign-in of T3's own Clerk apps
(`infra/relay/src/http/Api.ts:1324`, `infra/relay/src/auth/IdentityProvider.ts:174`). So Skynet needs its own copy.
T3's code has the MIT licence: keep the licence file. Its `TRADEMARK.md` does not give the name or the logo.

## 1. Accounts

| Service | For | Cost driver |
| --- | --- | --- |
| Cloudflare, paid Workers plan, with two DNS zones | the relay, the tunnels, queues, Durable Objects, R2, deletion mail | requests, one tunnel for each linked computer, two timers (each 1 and 5 minutes) |
| PlanetScale Postgres | the relay's data | the size of the database: a fixed price each month |
| Clerk, production instance | accounts and sign-in | active users, and the plan that the settings below need |
| Axiom | traces and logs | the amount of data |
| AWS KMS, one key | seals the secrets in the deploy state | the key: a fixed price each month |

Look up the prices before the OK. This file gives none, because they change.

## 2. Clerk

1. Restrict the sign-ups: an allow list, or invitations only.
2. Turn on sign-in with an **email verification code**, and the **Native API**. Skynet signs in to another computer with them.
3. Make the JWT template `t3-relay` with the claims `{ "aud": "t3-code-relay" }`.
4. Make a **public** OAuth application. Scopes: `openid profile email offline_access`. Redirect: `http://127.0.0.1:34338/callback`.
   Ask Clerk to allow the **device authorization grant** for it. Skynet's sign-in uses that grant.
5. After the deploy, add the webhook `https://<relay address>/v1/webhooks/clerk` for `user.deleted`.

## 3. Deploy

Use a separate T3 checkout at the `t3Commit` of `desktop/engine/pin.json`. Never deploy from the checkout of the engine.

T3's deploy configuration does not fit as it is, for three reasons:

- `infra/relay/src/db.ts:44-56` fixes the size of T3's database (`PS_1280`, two replicas). No setting changes it.
- `infra/relay/src/accounts/AccountEmails.ts` sends a mail in the name of T3 Tools when an account is deleted.
- `infra/state-key` gives the GitHub repository of T3 access to the key. **Do not deploy that stack.**

`local-engine/relay/own-copy.patch` repairs the first two. `own-relay.test.ts` checks that it fits the pinned source.

1. `git apply <skynet>/local-engine/relay/own-copy.patch`, then `pnpm install --frozen-lockfile`.
2. In AWS, make a symmetric KMS key with rotation and the alias `alias/t3code-alchemy-state`. Sign in to AWS for the deploy.
   Never delete this key while the relay exists: the sealed secrets are lost without it.
3. Copy `infra/relay/.env.example` to `infra/relay/.env` and fill it in:

   | Setting | Value |
   | --- | --- |
   | `RELAY_API_ZONE_NAME`, `RELAY_TUNNEL_ZONE_NAME` | the two DNS zones. The relay gets `relay.<first zone>` |
   | `CLERK_PUBLISHABLE_KEY`, `CLERK_JWT_AUDIENCE` | the public key, and `t3-code-relay` |
   | `CLERK_SECRET_KEY` | secret, only here |
   | `CLERK_WEBHOOK_SIGNING_SECRET` | secret, after step 5 of Clerk. Then deploy again |
   | `APNS_ENABLED` | `false`: Skynet has no phone app |
   | `FCM_SERVICE_ACCOUNT`, `T3CHAT_LINK_SECRET` | leave out |
   | `RELAY_TUNNEL_CLEANUP_MODE` | `dry-run` first. Read the log, then `enabled` |

4. Give the deploy its own access in the shell, from a password manager: `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN`,
   `PLANETSCALE_ORGANIZATION`, `PLANETSCALE_API_TOKEN_ID`, `PLANETSCALE_API_TOKEN`, `AXIOM_ORG_ID`, `AXIOM_TOKEN`.
   The relay itself does not get these.
5. `vp run --filter t3code-relay plan -- --stage prod`. Read the plan. Then the same with `deploy`.
   The stage must be `prod`: only it makes the database.

## 4. Turn it on in Skynet

Four values, all public. Put them in the `default=` of these fields in `backend/core/config.py`, in a PR, and make a new build:

| Field | Value |
| --- | --- |
| `SKYNET_T3_CONNECT_RELAY_URL` | `https://relay.<first zone>` |
| `SKYNET_T3_CONNECT_CLERK_KEY` | the publishable key (`pk_live_…`), never the secret key |
| `SKYNET_T3_CONNECT_CLIENT_ID` | the client id of the OAuth application |
| `SKYNET_T3_CONNECT_JWT_TEMPLATE` | `t3-relay`, which is the default |

A variable of the shell or a `.env` file does not reach the backend of the desktop app
(`desktop/src/main/shell-env.ts`). They work only for a backend that you start by hand.

Then check with two real computers: sign in, link, open a guest link, call a webhook, connect by sign-in, unlink.

- Turn on "approve new devices" on each computer. Else each sign-in to the account can open the linked computers.
- A page that replaces the app reads the public settings with `watch("connect", "watch", [], …)`, in `connectConfig`.
  The simple way is to use the `connect` group: then the app signs in, not the page. A `pk_live_` key accepts only
  pages on the domain of the Clerk instance, so a page on another address cannot sign in by itself.
- No notices reach T3's phone app, because it signs in to T3's relay. A phone that is paired by link works through the tunnel.

## 5. What the relay can see

- The account id and email address, and the name, system and version of each linked computer.
- The network address of a device that asks to join, as a digest, with its country, city and network.
- The public address of each computer and the secret of its tunnel.
- The title and state of running chats, only when the user turns that on.
- Each webhook request. It stores the full request only when "hold webhooks" is on and the computer is offline.
- Traces with user ids in Axiom, for about 30 days.

It does not get chats, files or session tokens. But Cloudflare ends the encryption of the tunnel, so Cloudflare can
technically read its traffic. A person who steals the signing key of the relay can ask each linked computer for access.
"Approve new devices" is the protection against that.

## 6. Turn it off

1. Make `SKYNET_T3_CONNECT_RELAY_URL` empty and ship a build. While one value is empty, nothing goes to a relay. The screens say
   that it is off. The next start of the engine removes the stored link.
2. To stop it at once for all builds, disable the OAuth application in Clerk, and in Cloudflare the relay's Worker **and the tunnels**.
   Guests and phones use the tunnel directly, so a stopped Worker alone does not end their access.
3. To delete the relay itself, do these steps in this order. They come from the source of T3 and Alchemy. Nobody ran them.
   1. The database and the signing key have a protection (`RemovalPolicy.protect` in `infra/relay/src/db.ts` and
      `infra/relay/src/auth/CloudMintKeyPair.ts`). With it, `destroy` stops before it deletes anything. In the separate checkout,
      remove the protection in both files. **Then `destroy` deletes the database and all its data.** To keep the database,
      write `RemovalPolicy.retain()` in `db.ts` in its place. Delete it later by hand in PlanetScale.
   2. `vp run --filter t3code-relay deploy -- --stage prod`. The stored state has the protection too, and only a deploy removes it.
   3. `vp run --filter t3code-relay destroy -- --stage prod`.
   4. Delete by hand the tunnels and their DNS records, which the relay made while it ran. The DNS zones stay.
   5. Delete the KMS key last. The deploy and the destroy need it to read the state.
